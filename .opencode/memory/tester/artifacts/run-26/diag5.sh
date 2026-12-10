#!/bin/sh
# Run-26 §5 read-only diagnosis: is the USB disk device still present and
# what is bound to it? The sysfs delete removed /dev/sda and the SCSI rescan
# fails with EINVAL, so we need to see the USB-level state before recovery.
echo "=== USB_DEV_3_10 ==="
ls -d /sys/bus/usb/devices/3-10 2>&1
echo "=== IFACE_1_0_DRIVER ==="
ls -l /sys/bus/usb/devices/3-10:1.0/driver 2>&1
echo "=== IFACE_1_1_DRIVER ==="
ls -l /sys/bus/usb/devices/3-10:1.1/driver 2>&1
echo "=== SCSI_HOSTS ==="
ls /sys/class/scsi_host/ 2>&1
echo "=== HOST0_STATE ==="
cat /sys/class/scsi_host/host0/state 2>&1
echo "=== DEVS ==="
ls /dev/sd* 2>&1
echo "=== DMESG_TAIL ==="
dmesg 2>&1 | tail -20
echo "=== DATE ==="
date
