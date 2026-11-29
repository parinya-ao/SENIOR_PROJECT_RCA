#pragma once

namespace sd_lab {

struct Power {
  bool lora;
  bool sd;
  bool gnss;
};

enum class Bus { kReady, kIdle, kRouteFailed };

template <typename Pins>
Bus Start(Pins& pins, Power power) {
  pins.Release();
  pins.Gnss(power.gnss);
  const bool shared_bus = power.lora && power.sd;
  if (shared_bus && !pins.Route()) return Bus::kRouteFailed;

  pins.LoRa(power.lora);
  if (power.lora) pins.WaitUs(100U);
  pins.Sd(power.sd);
  if (power.sd) pins.WaitUs(100U);
  if (!shared_bus) {
    if (power.lora) pins.CheckLoRaLiveness();
    return Bus::kIdle;
  }

  pins.IdleBus();
  pins.WaitMs(1000U);
  return Bus::kReady;
}

}  // namespace sd_lab
