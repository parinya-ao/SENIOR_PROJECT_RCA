"""Render the board wiring header and the PlatformIO layout from the typed contract."""

from tools.contract.schema import Board, Contract
from tools.core.errors import ContractError
from tools.generation.provenance import banner

_PINS = (
    ("MOSI", "mosi"),
    ("MISO", "miso"),
    ("SCK", "sck"),
    ("CS", "cs"),
    ("RST", "rst"),
    ("IRQ", "irq"),
    ("DIO1", "dio1"),
    ("ENABLE", "enable"),
    ("SD_CS", "sd_cs"),
    ("SD_ENABLE", "sd_enable"),
    ("SD_DETECT", "sd_detect"),
    ("LED1", "led1"),
    ("LED2", "led2"),
    ("GPS_ENABLE", "gps_enable"),
)


def _role_block(board: Board, boot_pages: int, code_pages: int) -> list[str]:
    lines = [
        f"#define LORA_SPI_ROUTE {board.spi_route}",
        f"#define LORA_BOOTSIZE_PAGES {boot_pages}U",
        f"#define LORA_CODESIZE_PAGES {code_pages}U",
    ]
    if board.radio_enable_active_level is not None:
        lines.append(f"#define LORA_POWER_ACTIVE_LEVEL {board.radio_enable_active_level}")
    for macro, field in _PINS:
        pin = getattr(board.pins, field)
        if pin is not None:
            lines.append(f"#define LORA_PIN_{macro} PIN_{pin}")
    return lines


def render_board(contract: Contract) -> str:
    """Return the role-selected board header; exactly one LORA_ROLE_* must be defined."""
    sender, receiver = contract.gateway, contract.receiver
    blocks = (("SENDER", sender), ("RECEIVER", receiver))
    lines = [
        banner(contract.fingerprint, contract.upstream_commit).rstrip("\n"),
        "#ifndef FOTA_BOARD_CONFIG_H_",
        "#define FOTA_BOARD_CONFIG_H_",
        "",
        '#include "fota_memory_layout.h"',
        "",
        "#define LORA_FLASH_BYTES FOTA_FLASH_BYTES",
        "#define LORA_FLASH_PAGE_BYTES FOTA_FLASH_PAGE_BYTES",
        "#define LORA_EEPROM_BYTES FOTA_EEPROM_BYTES",
        f"#define LORA_SENDER_ADDRESS {sender.board.node_address}",
        f"#define LORA_RECEIVER_ADDRESS {receiver.board.node_address}",
        "",
        "#if defined(LORA_ROLE_SENDER) == defined(LORA_ROLE_RECEIVER)",
        '#error "Define exactly one of LORA_ROLE_SENDER and LORA_ROLE_RECEIVER."',
    ]
    for name, role in blocks:
        lines.append(f"#elif defined(LORA_ROLE_{name})")
        lines += _role_block(role.board, role.bootsize_fuse, role.codesize_fuse)
        if role is receiver:
            power = contract.power
            lines += ["", "#ifdef __cplusplus"]
            for pin, enabled in (("LoRa", power.lora), ("Sd", power.sd), ("Gnss", power.gnss)):
                lines.append(f"inline constexpr bool kPower{pin} = {str(enabled).lower()};")
            lines.append("#endif")
    lines += ["#endif", "", "#endif  // FOTA_BOARD_CONFIG_H_", ""]
    return "\n".join(lines)


def render_ini(contract: Contract) -> str:
    """Return the PlatformIO settings parsed before the pre-build hook runs."""
    receiver, sender = contract.receiver, contract.gateway
    if sender.image_source is None or receiver.boot_region is None:
        msg = "contract lacks the Sender image window or the Receiver bootloader"
        raise ContractError(msg)
    return (
        banner(contract.fingerprint, contract.upstream_commit, ";")
        + "[fota_layout]\n"
        + f"sender_app_start = {sender.app_region.start:#x}\n"
        + f"sender_image_address = {sender.image_source.start:#X}\n"
        + f"receiver_boot_start = {receiver.boot_region.start:#x}\n"
        + f"receiver_app_start = {receiver.app_region.start:#x}\n"
        + f"receiver_bootsize = {receiver.bootsize_fuse:#04x}\n"
        + f"receiver_codesize = {receiver.codesize_fuse:#04x}\n"
    )
