"""Guard LED2 as the LoRa TX indicator: lit only between an accepted send and send_done."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APPS = ("src/sender/fota_app.cpp", "src/receiver/app/fota_app.cpp")
WRITE = "digitalWriteFast(LORA_PIN_LED2, transmit_led_.on() ? LOW : HIGH)"


def _body(text: str, signature: str) -> str:
    start = text.index(signature)
    return text[start : text.index("\n  }\n", start)]


def test_led2_follows_lora_transmission() -> None:
    """Both roles light LED2 on an accepted send, clear it on completion, and boot it off."""
    for relative in APPS:
        text = (ROOT / relative).read_text()
        send = _body(text, "bool RadioSend(")
        assert "if (sent)" in send, relative
        assert "transmit_led_.Started()" in send, relative
        assert "transmit_led_.Done()" in _body(text, "bool RadioSendDone("), relative
        assert WRITE in text, relative
        off = text.index("digitalWriteFast(LORA_PIN_LED2, HIGH)")
        assert off < text.index("pinModeFast(LORA_PIN_LED2, OUTPUT)"), relative


def test_transmit_led_has_one_shared_owner() -> None:
    """Both roles reuse one TransmitLed; the Receiver never includes Sender code."""
    owners = [p for p in (ROOT / "src").rglob("*.h") if "class TransmitLed" in p.read_text()]
    assert owners == [ROOT / "src/shared/fota/transmit_led.h"]
    assert '#include "sender/' not in (ROOT / APPS[1]).read_text()
