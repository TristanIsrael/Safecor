#!/bin/sh
# Run-26 §5 recovery: rebind usb-storage to re-add the disk.
# The sysfs delete removed the SCSI disk and unbound usb-storage from the
# interfaces (device 3-10 still present, no driver on its interfaces, host0
# running but empty). Rebinding usb-storage to the storage interface forces
# the SCSI host + disk to be recreated; the udev rule then remounts it.
echo "=== IFACE CLASSES ==="
echo "1.0: $(cat /sys/bus/usb/devices/3-10:1.0/bInterfaceClass 2>&1)"
echo "1.1: $(cat /sys/bus/usb/devices/3-10:1.1/bInterfaceClass 2>&1)"
echo "=== TRY BIND 3-10:1.0 ==="
echo 3-10:1.0 > /sys/bus/usb/drivers/usb-storage/bind 2>&1
echo "RC10=$?"
sleep 4
echo "=== DEVS_AFTER_1_0 ==="
ls /dev/sd* 2>&1
if ! ls /dev/sd* >/dev/null 2>&1; then
  echo "=== TRY BIND 3-10:1.1 ==="
  echo 3-10:1.1 > /sys/bus/usb/drivers/usb-storage/bind 2>&1
  echo "RC11=$?"
  sleep 4
  echo "=== DEVS_AFTER_1_1 ==="
  ls /dev/sd* 2>&1
fi
echo "=== SCSI_HOSTS ==="
ls /sys/class/scsi_host/ 2>&1
echo "=== DMESG_TAIL ==="
dmesg 2>&1 | tail -20
echo "=== DATE ==="
date
