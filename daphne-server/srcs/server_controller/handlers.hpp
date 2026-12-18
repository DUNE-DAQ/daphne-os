#pragma once

#include <functional>
#include <memory>
#include <string>
#include <unordered_map>

#include "daphneV3_high_level_confs.pb.h"
#include "server_controller/gateware.hpp"
#include "server_controller/afe_readback_policy.hpp"

class Daphne;

namespace daphne_sc {
std::string control_error_payload(daphne::MessageTypeV2 type, const std::string& message);

using V2Handler = std::function<void(const std::string& req_payload, std::string& resp_payload, Daphne& daphne)>;

std::unordered_map<daphne::MessageTypeV2, V2Handler> make_v2_handlers(
    GatewareMode mode,
    std::shared_ptr<Mmio32> full_stream_mmio = nullptr,
    AfeReadbackPolicy afe_readback_policy = AfeReadbackPolicy::kStrict,
    bool dma_selftrigger = false);

}  // namespace daphne_sc
