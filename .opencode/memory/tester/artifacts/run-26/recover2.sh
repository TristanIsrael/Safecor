#!/bin/sh
# Run-26 §5 recovery: rebind usb-storage to the disk interface 3-2:1.0.
# The disk is 3-2 (vid=abcd pid=1234 prod=UDisk). The sysfs delete removed
# /dev/sda and unbound usb-storage from 3-2:1.0. Rebinding re-creates the
# SCSI host + disk; the udev rule then remounts it.
echo "IFACE_DRIVER: $(basename "$(readlink /sys/bus/usb/devices/3-2:1.0/driver 2>/dev/null)" 2>/dev/null)"
echo "IFACE_CLASS: $(cat /sys/bus/usb/devices/3-2:1.0/bInterfaceClass 2>&1)"
echo 3-2:1.0 > /sys/bus/usb/drivers/usb-storage/bind 2>&1
echo "BIND_RC=$?"
sleep 4
echo "DEVS: $(ls /dev/sd* 2>&1)"
echo "SCSI_HOSTS: $(ls /sys/class/scsi_host/ 2>&1)"
echo "DATE: $(date)"
