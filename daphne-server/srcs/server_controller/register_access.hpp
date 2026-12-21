#pragma once

#include <set>
#include <stdexcept>
#include <vector>

#include "FpgaRegDict.hpp"
#include "daphneV3_high_level_confs.pb.h"
#include "server_controller/gateware.hpp"

namespace daphne_sc {

// Only digital self-trigger words are safe to update without invalidating AFE
// alignment. Never accept physical addresses or general-purpose register offsets.
inline daphne::RegisterAccessResponse access_registers(
    const daphne::RegisterAccessRequest& request, const GatewareIdentity& identity,
    Mmio32& stuff, Mmio32& thresholds) {
  const bool dma = has_dma_selftrigger(identity);
  if (!dma && identity.variant != static_cast<uint32_t>(GatewareMode::kSelfTrigger))
    throw std::invalid_argument("No self-trigger register bank");
  if (!identity.build_id || request.expected_build_id() != identity.build_id)
    throw std::invalid_argument("Gateware build mismatch");
  if (request.operations_size() < 1 || request.operations_size() > 46)
    throw std::invalid_argument("Expected 1..46 register operations");

  static const FpgaRegDict dict;
  static const std::set<std::string> controls{
      "triggerEnableLow", "triggerEnableHigh",
      "selfTriggerCompensatorEnableLow", "selfTriggerCompensatorEnableHigh",
      "selfTriggerInvertEnableLow", "selfTriggerInvertEnableHigh"};
  struct Word {
    const daphne::RegisterOperation* op;
    Mmio32* io;
    uint64_t address;
    uint32_t mask;
    uint32_t previous;
  };
  std::vector<Word> words;
  std::set<std::string> names;
  const auto& map = dict.getRegisterMap();
  for (const auto& op : request.operations()) {
    const auto& name = op.name();
    const auto entry = map.find(name);
    const bool threshold = name.rfind("selfTriggerThreshold_", 0) == 0;
    if (entry == map.end() || (!threshold && !controls.count(name)) || !names.insert(name).second)
      throw std::invalid_argument("Unknown, unavailable or duplicate register: " + name);
    const auto& [offset, fields] = entry->second;
    const auto bits = fields.at(threshold ? "THRESHOLD" : "DATA");
    const auto mask = UINT32_MAX >> (31 - bits.second);
    if (op.has_write_value() && op.write_value() > mask)
      throw std::invalid_argument("Value exceeds field width: " + name);
    const uint64_t address = 0x80000000ULL + offset;
    if (dma && threshold) {
      const auto channel = (address - kSelfTriggerBaseAddress) / 0x20;
      if (channel >= 32 || !(kDmaSelfTriggerSources & (1U << channel)))
        throw std::invalid_argument("No DMA CFD for " + name);
    }
    words.push_back({&op, threshold ? &thresholds : &stuff, address, mask, 0});
  }

  // Check every precondition before the first write. The router serializes
  // this batch with captures. Individual FPGA writes are sequential.
  daphne::RegisterAccessResponse result;
  for (auto& word : words) {
    word.previous = word.io->read32(word.address) & word.mask;
    if (word.op->has_expected_value() && word.previous != word.op->expected_value())
      throw std::runtime_error("Register changed: " + word.op->name());
    (*result.mutable_values())[word.op->name()] = word.previous;
  }
  std::vector<const Word*> changed;
  try {
    for (const auto& word : words) {
      if (!word.op->has_write_value() || word.op->write_value() == word.previous) continue;
      changed.push_back(&word);
      word.io->write32(word.address, word.op->write_value());
      const auto actual = word.io->read32(word.address) & word.mask;
      if (actual != word.op->write_value())
        throw std::runtime_error("Readback mismatch: " + word.op->name());
      (*result.mutable_values())[word.op->name()] = actual;
    }
  } catch (...) {
    bool restored = true;
    for (auto it = changed.rbegin(); it != changed.rend(); ++it) {
      const auto& w = **it;
      try {
        w.io->write32(w.address, w.previous);
        if ((w.io->read32(w.address) & w.mask) != w.previous) restored = false;
      } catch (...) { restored = false; }
    }
    if (!restored) throw std::runtime_error("Register rollback failed; verify hardware state");
    throw;
  }
  result.set_success(true);
  return result;
}

}  // namespace daphne_sc
