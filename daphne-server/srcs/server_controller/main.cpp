#include <cstdlib>
#include <csignal>
#include <atomic>
#include <cstdint>
#include <iomanip>
#include <iostream>
#include <memory>
#include <optional>
#include <string>
#include <thread>
#include <vector>

#include <zmq.hpp>

#include "CLI/CLI.hpp"
#include "Daphne.hpp"
#include "server_controller/devmem_mmio.hpp"
#include "server_controller/gateware.hpp"
#include "server_controller/hardware_admission.hpp"
#include "server_controller/handlers.hpp"
#include "server_controller/register_access.hpp"
#include "server_controller/monitoring.hpp"
#include "server_controller/router_server.hpp"
#include "server_controller/dma_service.hpp"

namespace {
std::atomic<bool> stopping{false};
static_assert(std::atomic<bool>::is_always_lock_free, "signal-safe stop flag");
void request_stop(int) { stopping.store(true); }
}

int main(int argc, char* argv[]) {
  CLI::App app{"daphneServer"};

  std::string bind_endpoint = "tcp://*:9876";
  std::string gateware_mode_value;
  std::string expected_gateware_build_id_value;
  bool disable_monitoring = false;
  bool dma = false;
  std::string dma_afe_readback_policy_value = "strict";
  daphne_sc::DmaServiceOptions dma_options;
  int monitor_period_ms = 200;

  daphne_sc::RouterServerOptions server_opts;

  app.add_option("--bind", bind_endpoint, "ZeroMQ bind endpoint")->default_val(bind_endpoint);
  app.add_option("--gateware-mode", gateware_mode_value,
                 "Expected gateware variant: self-trigger, full-stream or raw-dma")
      ->required();
  app.add_option("--expected-gateware-build-id", expected_gateware_build_id_value,
                 "Optional expected 32-bit gateware build ID (decimal or 0x-prefixed hex)");
  app.add_flag("--disable-monitoring", disable_monitoring, "Disable background I2C monitoring threads");
  app.add_flag("--dma", dma, "Explicitly select raw-DMA acquisition (requires raw-dma gateware)");
  app.add_option("--dma-afe-readback-policy", dma_afe_readback_policy_value,
                 "ADC SPI value mismatches: strict (fail) or warn (continue with warnings); DMA only")
      ->default_val("strict");
  app.add_option("--monitor-period-ms", monitor_period_ms, "Monitoring period in milliseconds")
      ->default_val(monitor_period_ms);

  app.add_option("--sndhwm", server_opts.sndhwm, "ZMQ SNDHWM")->default_val(server_opts.sndhwm);
  app.add_option("--rcvhwm", server_opts.rcvhwm, "ZMQ RCVHWM")->default_val(server_opts.rcvhwm);
  app.add_option("--sndbuf", server_opts.sndbuf, "ZMQ SNDBUF bytes")->default_val(server_opts.sndbuf);
  app.add_option("--max-envelope-bytes", server_opts.max_envelope_bytes, "Max incoming envelope bytes")
      ->default_val(server_opts.max_envelope_bytes);

  try {
    app.parse(argc, argv);
  } catch (const CLI::ParseError& e) {
    return app.exit(e);
  }

  constexpr int kConfigurationErrorExit = 78;
  daphne_sc::GatewareMode gateware_mode;
  std::optional<uint32_t> expected_gateware_build_id;
  try {
    gateware_mode = daphne_sc::parse_gateware_mode(gateware_mode_value);
    if (dma != (gateware_mode == daphne_sc::GatewareMode::kRawDma))
      throw std::invalid_argument("BACKEND_MISMATCH: raw-dma requires --dma; other modes must omit it");
    dma_options.afe_readback_policy = daphne_sc::parse_afe_readback_policy(dma_afe_readback_policy_value);
    if (!dma && dma_options.afe_readback_policy != daphne_sc::AfeReadbackPolicy::kStrict)
      throw std::invalid_argument("DMA AFE readback policy warn requires --dma and raw-dma gateware");
    if (!expected_gateware_build_id_value.empty()) {
      expected_gateware_build_id =
          daphne_sc::parse_gateware_build_id(expected_gateware_build_id_value);
    }
  } catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return kConfigurationErrorExit;
  }

  daphne_sc::GatewareIdentity identity;
  try {
    if (dma) daphne_sc::require_applied_overlay();
    constexpr size_t kIdentityWindowLength =
        daphne_sc::kGatewareIdentityBuildAddress -
        daphne_sc::kGatewareCapabilitiesAddress + sizeof(uint32_t);
    daphne_sc::DevMemWindowMmio32 identity_mmio(
        daphne_sc::kGatewareCapabilitiesAddress, kIdentityWindowLength);
    identity = daphne_sc::probe_gateware_identity(identity_mmio);
    daphne_sc::validate_gateware_identity(identity, gateware_mode, expected_gateware_build_id);
  } catch (const std::exception& e) {
    // This check intentionally happens before Daphne construction because its
    // hardware drivers can write MMIO/I2C/SPI registers during initialization.
    std::cerr << "Gateware admission failed before hardware initialization: " << e.what() << '\n';
    return kConfigurationErrorExit;
  }
  if (!expected_gateware_build_id) {
    std::cerr << "WARNING: --expected-gateware-build-id was not supplied; "
                 "mode and ABI are enforced, but this build is not pinned\n";
  }

  std::shared_ptr<daphne_sc::Mmio32> full_stream_mmio;
  if (gateware_mode == daphne_sc::GatewareMode::kFullStream) {
    try {
      full_stream_mmio = std::make_shared<daphne_sc::DevMemWindowMmio32>(
          daphne_sc::kFullStreamMuxBaseAddress,
          daphne_sc::kFullStreamMuxWindowLength);
      // Fail closed on every process start.  A previous server may have died
      // while streaming, so do not construct Daphne (which can touch the
      // front-end hardware) until the stream domain has acknowledged idle.
      daphne_sc::disable_full_stream_outputs(*full_stream_mmio);
    } catch (const std::exception& e) {
      std::cerr << "Failed to map and quiesce the full-stream mux before hardware initialization: "
                << e.what() << '\n';
      return kConfigurationErrorExit;
    }
  }

  zmq::context_t context(1);
  daphne_sc::set_raw_dma_register_policy(dma);
  Daphne daphne(!dma);
  std::unique_ptr<daphne_sc::DmaService> dma_service;
  if (dma) dma_service = std::make_unique<daphne_sc::DmaService>(daphne, identity, dma_options);
  server_opts.dma = dma_service.get(); server_opts.stop = &stopping;
  std::signal(SIGINT, request_stop); std::signal(SIGTERM, request_stop);

  std::vector<std::thread> monitor_threads;
  if (!disable_monitoring) {
    daphne_sc::MonitoringOptions opts;
    opts.period = std::chrono::milliseconds(monitor_period_ms);
    opts.stop = &stopping;
    monitor_threads = daphne_sc::start_monitoring(daphne, opts);
  }

  std::cout << "Starting daphneServer\n";
  if (dma) {
    std::cout << "DMA AFE readback policy: " << dma_afe_readback_policy_value << '\n';
    const auto notice = daphne_sc::afe_readback_notice(dma_options.afe_readback_policy);
    if (!notice.empty()) std::cerr << notice << std::endl;
  }
  std::cout << "Bind: " << bind_endpoint << "\n";
  std::cout << "Gateware: " << daphne_sc::gateware_mode_name(gateware_mode)
            << ", register ABI 0x" << std::hex << identity.abi << ", build 0x"
            << identity.build_id << std::dec << "\n";
  if (disable_monitoring) {
    std::cout << "Monitoring: disabled\n";
  } else {
    std::cout << "Monitoring period: " << monitor_period_ms << " ms\n";
  }

  auto handlers = daphne_sc::make_v2_handlers(
      gateware_mode, full_stream_mmio, dma_options.afe_readback_policy,
      daphne_sc::has_dma_selftrigger(identity));
  server_opts.gateware_build_id = identity.build_id;
  if (gateware_mode == daphne_sc::GatewareMode::kSelfTrigger || daphne_sc::has_dma_selftrigger(identity)) {
    handlers.emplace(daphne::MT2_REGISTER_ACCESS_REQ,
        [identity, gateware_mode](const std::string& in, std::string& out, Daphne&) {
          daphne::RegisterAccessRequest request;
          daphne::RegisterAccessResponse response;
          try {
            if (!request.ParseFromString(in)) throw std::invalid_argument("Bad register request");
            daphne_sc::require_live_gateware(identity, gateware_mode);
            daphne_sc::DevMemWindowMmio32 stuff(0x94000000ULL, 0x100);
            daphne_sc::DevMemWindowMmio32 thresholds(daphne_sc::kSelfTriggerBaseAddress, 40 * 0x20);
            response = daphne_sc::access_registers(request, identity, stuff, thresholds);
          } catch (const std::exception& e) { response.set_message(e.what()); }
          out = response.SerializeAsString();
        });
  }
  try { daphne_sc::run_router_server(context, bind_endpoint, daphne, handlers, server_opts); }
  catch (const std::exception& e) { std::cerr << "Router stopped: " << e.what() << '\n'; }
  stopping.store(true);
  if (dma_service) dma_service->shutdown();

  for (auto& t : monitor_threads) {
    if (t.joinable()) t.join();
  }

  return 0;
}
