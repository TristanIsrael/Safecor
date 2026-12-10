#!/bin/sh
# Run-26 §5 recovery: unbind/rebind usb-storage on 3-2:1.0 to recreate the disk.
# usb-storage is bound but the SCSI disk was deleted and not recreated; the
# host rescan fails with EINVAL. A full unbind/rebind forces usb-storage to
# re-probe and recreate the SCSI host + disk; udev then remounts it.
echo "UNBIND_START: $(date)"
echo 3-2:1.0 > /sys/bus/usb/drivers/usb-storage/unbind 2>&1
echo "UNBIND_RC=$?"
sleep 3
echo "BIND_START: $(date)"
echo 3-2:1.0 > /sys/bus/usb/drivers/usb-storage/bind 2>&1
echo "BIND_RC=$?"
sleep 5
echo "DEVS: $(ls /dev/sd* 2>&1)"
echo "SCSI_HOSTS: $(ls /sys/class/scsi_host/ 2>&1)"
echo "DATE: $(date)"
