"""Provisioning: how a device gets set up, kept apart from how we talk to it.

pi        Raspberry Pi 4B: flash Raspberry Pi OS to an SD card, cloud-init,
          install pi-hid-bridge on first boot (provisioning/pi/)
manual    nothing automated: the device is set up by hand (or, later, by a
          firmware flasher such as esptool / picotool / UF2 copy for ESP32-S3
          and Pico boards, not implemented yet)
"""

from aikvm.provisioning.base import ManualProvisioning, Provisioning  # noqa: F401
