#!/bin/sh
# Run-26 §5 single test read on the (possibly stale) /media/usb mount.
# Writes RC=<code> to /tmp/testread.rc. Run backgrounded (nohup) so a
# D-state hang cannot block the console session.
#   rc=1   -> fast EIO (expected failure mode after transport loss)
#   rc=124 -> timeout killed head (possible hang)
#   no file after ~12 s -> head stuck in D-state (timeout itself blocked)
rm -f /tmp/testread.rc
timeout 8 head -c 65536 '/media/usb/BIOS/M-C9549GGPA-1003.0[FED9].img' > /dev/null 2>&1
echo "RC=$?" > /tmp/testread.rc
