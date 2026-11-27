#ifndef SENIOR_PROJECT_RCA_STABLE_LIB_LORA_LORA_H_
#define SENIOR_PROJECT_RCA_STABLE_LIB_LORA_LORA_H_

#include <RadioLib.h>
#include <SPI.h>
#include <stddef.h>
#include <stdint.h>

// Defines the SX127x LoRa HAL while preserving the existing RadioHead header.
typedef uint8_t Address;

/// Owns one foreground LoRa interface and its RadioLib module. ISR callbacks
/// only update latches; call this API from the foreground. One initialized
/// instance is supported per MCU. Send and receive use fixed 255-byte stack
/// buffers and preserve the existing four-byte RadioHead header.
class LoRa {
 public:
  /// Binds chip-select, IRQ, reset and DIO1 Arduino pins without hardware I/O.
  /// @param cs_pin Chip-select Arduino pin.
  /// @param irq_pin DIO0 interrupt pin.
  /// @param rst_pin Radio reset pin.
  /// @param dio1_pin DIO1 Arduino pin.
  LoRa(uint32_t cs_pin, uint32_t irq_pin, uint32_t rst_pin, uint32_t dio1_pin);

  /// Configures the radio and starts continuous RX. On failure the object
  /// remains uninitialized.
  /// @param my_addr Local wire address.
  /// @param freq Center frequency in MHz.
  /// @param tx_power Output power in dBm.
  /// @param long_range Nonzero to select the long-range PHY.
  /// @return RadioLib status. Zero means continuous RX is armed.
  int16_t init(Address my_addr, float freq, int8_t tx_power,
               uint8_t long_range);

  /// Returns SX127x RegVersion captured during init; zero means it was not
  /// read.
  /// @return SX127x RegVersion, or zero before a successful register read.
  uint8_t version() const { return _radio_version; }
  /// Reads one SX127x register while the foreground owns an idle radio bus.
  /// @param address SX127x register address.
  /// @return Register value read over SPI.
  uint8_t read_register(uint8_t address) {
    return _hardware.SPIreadRegister(address);
  }

  /// Switches to LoRa standby and verifies the programmed HF op mode.
  /// @return RadioLib status, with zero for verified standby.
  int16_t park();

  /// Checks the RX callback latch without touching SPI.
  /// @return True if a packet is latched on an initialized radio.
  bool available();

  /// Copies `len` payload bytes after the existing header and starts async TX
  /// to `dst`. `pkt` is borrowed only for this call. Returns a RadioLib status;
  /// on failure TX state is cleared and RX re-arm is attempted.
  /// @param dst Destination wire address.
  /// @param pkt Payload borrowed for this call.
  /// @param len Payload length in bytes.
  /// @return RadioLib status. Zero means TX started.
  int16_t send(Address dst, const uint8_t* pkt, uint8_t len);

  /// Same as send(), with `campaign_id` encoded little-endian in the existing
  /// RadioHead ID/flags header bytes. Zero preserves the legacy header values.
  /// @param dst Destination wire address.
  /// @param campaign_id Campaign encoded in the radio header.
  /// @param pkt Payload borrowed for this call.
  /// @param len Payload length in bytes.
  /// @return RadioLib status. Zero means TX started.
  int16_t send(Address dst, uint16_t campaign_id, const uint8_t* pkt,
               uint8_t len);
  /// Calls finishTransmit and re-arms RX after a completed TX.
  /// @param tx_done Optional output for the TxDone latch.
  /// @param rx_rearm Optional output for the RX rearm status.
  /// @return Zero for pending TX, one for idle or completed TX with RX armed,
  ///   or a negative RadioLib status.
  int16_t send_done(bool* tx_done = nullptr, int16_t* rx_rearm = nullptr);

  /// Reads one latched packet, fills source/destination/payload length, then
  /// re-arms RX. `capacity` bounds writes to `pkt`; after pointer validation,
  /// `len` is zeroed before reading.
  /// Returns a RadioLib status or RX_TIMEOUT when no packet is latched. Source
  /// and destination are written only after a successful read.
  /// @param src Output source address.
  /// @param dst Output destination address.
  /// @param pkt Output payload buffer.
  /// @param capacity Writable bytes in the payload buffer.
  /// @param len Output number of payload bytes read.
  /// @return RadioLib status.
  int16_t recv(Address* src, Address* dst, uint8_t* pkt, size_t capacity,
               uint8_t* len);

  /// Same as recv(), additionally returning the little-endian campaign ID from
  /// the existing RadioHead ID/flags header bytes.
  /// @param src Output source address.
  /// @param dst Output destination address.
  /// @param campaign_id Optional output campaign ID.
  /// @param pkt Output payload buffer.
  /// @param capacity Writable bytes in the payload buffer.
  /// @param len Output number of payload bytes read.
  /// @return RadioLib status.
  int16_t recv(Address* src, Address* dst, uint16_t* campaign_id, uint8_t* pkt,
               size_t capacity, uint8_t* len);

  /// Sleeps the radio and clears software RX/TX state on success.
  /// @return RadioLib status.
  int16_t sleep();

  /// Updates the transceiver output power.
  /// @param power Output power in dBm.
  /// @return RadioLib status.
  int16_t set_power(int8_t power) {
    return _module.setOutputPower(power, false);
  }

  /// Retunes the transceiver.
  /// @param freq Center frequency in MHz.
  /// @return RadioLib status.
  int16_t set_frequency(float freq) { return _module.setFrequency(freq); }

  /// Changes the address written into outgoing packet headers. This does not
  /// enable SX127x address filtering in LoRa mode.
  /// @param addr Local wire address.
  void set_my_address(uint8_t addr) { _my_addr = addr; }

  /// @return The local wire address.
  Address my_address() { return _my_addr; }

  /// @return Most recent packet RSSI in dBm.
  int16_t get_last_rssi() { return _last_rssi; }

 private:
  static LoRa* _active;
  /// @brief Latches completion from the RadioLib transmit callback.
  /// @note Runs in interrupt context and performs no SPI or logging.
  static void _sent_action();
  /// @brief Latches packet availability from the RadioLib receive callback.
  /// @note Runs in interrupt context and performs no SPI or packet parsing.
  static void _received_action();
  /// @brief Rearms continuous RX after a completed radio operation.
  /// @return RadioLib status from the receive-mode transition.
  int16_t receive_start();
  Module _hardware;
  SX1276 _module;
  Address _my_addr = 0;
  int16_t _last_rssi = 0;
  uint8_t _radio_version = 0;
  volatile bool _transmitting = false;
  volatile bool _received = false;
  bool _tx_pending = false;
  bool _initialized = false;
};

#endif  // SENIOR_PROJECT_RCA_STABLE_LIB_LORA_LORA_H_
