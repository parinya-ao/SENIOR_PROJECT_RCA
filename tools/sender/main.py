from intelhex import IntelHex

ih = IntelHex(
    "/home/parinya/univervity/final_proj/SENIOR_PROJECT_RCA/.pio/build/receiver_fota/firmware.hex"
)

firmware = ih.tobinarray().tobytes()

print(f"Start: 0x{ih.minaddr():X}")
print(f"End:   0x{ih.maxaddr():X}")
print(f"Size:  {len(firmware)} bytes")
print(f"Data:  {firmware[:16].hex(' ')}")
