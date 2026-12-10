#!/bin/sh
# Run-26 §5 comprehensive read-only USB diagnosis: list every USB device
# (skip interfaces), its bound driver, and identity, to locate the disk.
echo "=== USB_DEVICES ==="
for d in /sys/bus/usb/devices/[0-9]*; do
  name=$(basename "$d")
  case "$name" in
    *:*) continue ;;
  esac
  drv=$(basename "$(readlink "$d/driver" 2>/dev/null)" 2>/dev/null)
  vid=$(cat "$d/idVendor" 2>/dev/null)
  pid=$(cat "$d/idProduct" 2>/dev/null)
  prod=$(cat "$d/product" 2>/dev/null)
  echo "$name driver=${drv:-NONE} vid=$vid pid=$pid prod=$prod"
done
echo "=== SCSI_HOSTS ==="
ls /sys/class/scsi_host/ 2>&1
echo "=== DEVS ==="
ls /dev/sd* 2>&1
echo "=== DMESG_TAIL ==="
dmesg 2>&1 | tail -30
echo "=== DATE ==="
date
