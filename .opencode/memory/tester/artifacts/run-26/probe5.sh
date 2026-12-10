#!/bin/sh
# Run-26 §5 in-flight I/O probe (saphir-av-clamav): 600 full reads of the §2
# baseline content file, each bounded to 10 s. At the USB transport loss the
# in-flight read must terminate with an error (EIO -> rc=1), not hang
# (rc=124 = killed by timeout). Run backgrounded (nohup) just before the
# replug; results land in /tmp/dd5.status (per-iteration rc) and
# /tmp/dd5.err (dd stderr).
rm -f /tmp/dd5.err /tmp/dd5.status
date >> /tmp/dd5.status
seq 1 600 | while read i; do
  timeout 10 dd if=/media/usb/BIOS/M-C9549GGPA-1003.0[FED9].img of=/dev/null bs=128 2>>/tmp/dd5.err
  echo "iter $i rc=$?" >> /tmp/dd5.status
done
date >> /tmp/dd5.status
