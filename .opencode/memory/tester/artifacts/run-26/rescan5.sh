#!/bin/sh
# Run-26 §5 rescan-only retry. The sysfs delete already happened (replug #1,
# 15:27:37 UTC) and removed /dev/sda; the rescan in replug5.sh failed with
# EINVAL (async SCSI removal still in progress 2 s after the delete).
# Retry the rescan now that the host is quiescent. The udev rule remounts
# the disk when it comes back.
echo "RESCAN_START $(date)"
echo 1 > /sys/class/scsi_host/host0/scan
echo "RESCAN_DONE $(date)"
ls /dev/sd* 2>&1
