#include "server_controller/register_access.hpp"
#include <iostream>
#include <map>

using namespace daphne_sc;
namespace {
void check(bool ok) {
  if (!ok) throw std::runtime_error("register test failed");
}

struct Memory : Mmio32 {
  std::map<uint64_t, uint32_t> words;
  unsigned writes = 0;
  uint64_t drop_once = 0;
  uint32_t read32(uint64_t a) override { return words.at(a); }
  void write32(uint64_t a, uint32_t value) override {
    ++writes;
    if (drop_once == a) { drop_once = 0; return; }
    words.at(a) = value;
  }
};
}  // namespace

int main() {
  Memory stuff, threshold;
  stuff.words[0x94000020] = 0xF0F0F;
  threshold.words[0xA0010200] = 123;
  threshold.words[0xA0010220] = 456;
  GatewareIdentity id{kGatewareIdentityMagic, kGatewareAbiV2, 3, 0x6ba8480, 0x105f0};
  daphne::RegisterAccessRequest req;
  req.set_expected_build_id(id.build_id);
  req.add_operations()->set_name("triggerEnableLow");
  auto* ch16 = req.add_operations();
  ch16->set_name("selfTriggerThreshold_16");
  auto* ch17 = req.add_operations();
  ch17->set_name("selfTriggerThreshold_17");
  auto run = [&] { return access_registers(req, id, stuff, threshold); };
  auto reject = [&] {
    try { run(); } catch (const std::exception&) { return; }
    throw std::runtime_error("unsafe request accepted");
  };
  check(run().values().at("triggerEnableLow") == 0xF0F0F && threshold.writes == 0);
  ch16->set_write_value(0);
  ch17->set_write_value(0x10000000);
  reject();
  ch17->set_write_value(0x5000);
  for (auto name : {"afeGlobalControl", "selfTriggerThreshold_16", "selfTriggerThreshold_20",
                    "selfTriggerThreshold_40", "0xA0010220"}) {
    ch17->set_name(name);
    reject();
  }
  ch17->set_name("selfTriggerThreshold_17");
  ch17->set_expected_value(0);
  reject();
  ch17->set_expected_value(456);
  id.capabilities = 0x5F0;
  reject();
  id.capabilities |= kDmaSelfTriggerCapability;
  req.set_expected_build_id(123);
  reject();
  req.set_expected_build_id(id.build_id);
  check(threshold.writes == 0 && stuff.writes == 0);
  threshold.drop_once = 0xA0010220;
  reject();
  check(threshold.words.at(0xA0010200) == 123 && threshold.words.at(0xA0010220) == 456);
  auto reply = run();
  check(reply.success() && reply.values().at(ch16->name()) == 0 &&
        reply.values().at(ch17->name()) == 0x5000 && stuff.writes == 0);
  id.variant = 1;
  ch17->clear_expected_value();
  ch17->set_write_value(0x0FFFFFFF);
  check(run().values().at(ch17->name()) == 0x0FFFFFFF);
  std::cout << "Register map, validation, readback and rollback passed\n";
}
