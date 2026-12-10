# Alpine 3.24 integration

Alpine 3.24 has some differences from Alpine 3.21 that was used before. These differences prevented the system from booting.

## QEMU command line

The `qemu-system-X86_64` command has a `-machine` argument. `xl` adds this argument with the value `xenfv` but this value is not one of the expected values of QEMU. The correct value is `xenfv-4.2`.

The script `qemu-system-x86_64.cmd` which is already used to rewrite some QEMU arguments has been modified to rewrite `-machine xenfv` to `-machine xenfv-4.2`.

## Regression in GRUB

In Grub 2.14 there is a regression with multiboot2 which does not boot at all after the Xen kernel has been loaded. The solution is to downgrade GRUB in 2.12.
