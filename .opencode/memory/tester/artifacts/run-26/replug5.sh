#!/bin/sh
# Run-26 §5 USB replug on sys-usb (sysfs deviation, run-24 form):
# delete the USB SCSI device, then rescan the host. The disk comes back as
# /dev/sdX (possibly a different letter) and the udev rule remounts it.
echo "REPLUG_START $(date)"
echo 1 > /sys/block/sda/device/delete
sleep 2
echo 1 > /sys/class/scsi_host/host0/scan
echo "REPLUG_DONE $(date)"
