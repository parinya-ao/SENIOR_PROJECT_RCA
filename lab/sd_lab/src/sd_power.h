#pragma once

namespace sd_lab {

struct Power {
  bool lora;
  bool sd;
  bool gnss;
};

enum class Bus { kReady, kIdle, kRouteFailed, kUnsafe };

// Powers the selected rails and prepares the SD bus. With the LoRa rail off,
// the unpowered radio still sits on MOSI/MISO/SCK, so SPI1 is routed only after
// SharedBusSafe() proves no shared line is clamped, and IdleBus(false) must not
// drive any radio-only pin.
template <typename Pins>
Bus Start(Pins& pins, Power power) {
  pins.Release();
  pins.Gnss(power.gnss);
  pins.LoRa(power.lora);
  if (power.lora) pins.WaitUs(100U);
  pins.Sd(power.sd);
  if (power.sd) pins.WaitUs(100U);
  if (!power.sd) {
    if (power.lora) pins.CheckLoRaLiveness();
    return Bus::kIdle;
  }
  if (!power.lora) {
    if (!pins.SharedBusSafe()) return Bus::kUnsafe;
    if (!pins.Route()) return Bus::kRouteFailed;
  }

  pins.IdleBus(power.lora);
  pins.WaitMs(1000U);
  // Both rails: SPI1 stays off with the shared pins as inputs until the rails
  // are up and settled (legacy order); IdleBus then holds the idle levels.
  if (power.lora && !pins.Route()) return Bus::kRouteFailed;
  return Bus::kReady;
}

}  // namespace sd_lab
