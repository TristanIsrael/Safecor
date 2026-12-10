# Run 26 — Saphir appliance, WRL XenStore flood fix (safecor-lib 2.0-r5)

Date: 2026-12-10. Full sheet: `docs/plans/test-channels-migration/run-26.md`.

## Verdict (concise)

| §7 line | Result |
|---|---|
| **WRL fix (2.0-r5)** | **PASS — validated.** WRL 3→4→5→6, every new line a one-shot domain-creation burst; no sustained RS/NIF oscillation; xenstored PID 3704 throughout; domids stable. |
| Self-heal (sys-usb restart) | **PARTIAL.** domid cache updates, servers re-pin, auto-remount — but remounted mount not functional (D-state read) until the §4 reboot. |
| DomU reboot | **PASS.** monitor alive + visibly re-arming; direct mount remounts at boot, healthy. |
| USB replug self-heal (#280) | **FAIL (pre-existing, not a 2.0-r5 regression).** No self-heal; stale-mount D-state deadlock (F23-2/#280), heal blocked by F26-1. |
| Regressions (§6) | **PARTIAL (4/5 green).** EIO fast-fail FAIL (pre-existing F23-2/#280). |
| SEC-001 | carried over (single labeled disk). |

**Primary acceptance (WRL fix): MET.** The 2.0-r5 bounded-rebuild backoff removes the flood amplifier.

## WRL checkpoint sequence (post-boot, ts ≥ 10:21:27)

- **3** — boot baseline (10:22:12, 10:22:51 ×2; doms 1/3/4)
- **4** — +13:05:07 dom 5 (§3 sys-usb restart)
- **5** — +13:57:48 dom 6 (§4 clamav reboot)
- **6** — +18:04:56 dom 7 (§7 forced clamav restart)

All one-shot domain-creation bursts (identical shape to the boot baseline). Re-counted at 12:48, ~16:21, 17:55, 18:06 UTC — count only ever moved at a domain-creation event, never in steady state.

## Key findings

- **F26-1 (new, 2.0-r5)** — sustained client-side E2BIG loop on the DirectMountManager XenStore channel watch (F24-2 ring-buffer overflow, NOT a WRL flood). 582 lines as of 16:27 UTC (~1/5 s), give-ups at 14:08:34 & 14:15:50 (30 s suspension each), no Dom0 WRL. Consequence: channel watch dead → DirectMountManager cannot detect a USB replug and re-arm → **blocks the §5 self-heal**.
- **F23-2 / #280 (pre-existing)** — stale-mount read deadlock (D-state) instead of EIO fast-fail. Present in run 25; not a 2.0-r5 regression.
- **sysfs replug deviation** — SCSI rescan returns EINVAL (async removal in progress); disk did not come back. Recovery = **unbind/rebind** of USB interface `3-2:1.0`.
- **§3 stale-mount-after-restart hang** — watchdog remounted but mount not functional; resolved by the §4 reboot.

## Verified workarounds / procedures (run 26)

- **Forced-restart recovery of a stuck DomU** (run-24 pattern, re-verified): deploy `/tmp/forced-restart-clamav.py` (base64+tee) → `sudo -n python3` (root: `/tmp/mqtt-dom0.sock` is `mosquitto:mosquitto` `srwxrwx---`, `admin` not in group). Script: `Api().start(MqttFactory.create_mqtt_client_dom0("id"), domain_identifier="Dom0")` + `restart_domain("<name>", forced=True)`. Result: new domid, fresh boot, new sshfs (S-state), no D-state head, mount readable. WRL +1 one-shot burst (expected).
- **USB replug recovery** (when sysfs rescan fails): unbind/rebind the USB *interface* (`/sys/bus/usb/drivers/usb/unbind|bind` on `3-2:1.0`), then udev remounts. See `artifacts/run-26/recover3.sh`.
- **WRL count (post-boot only)**: `sudo -n grep -c "^2026-12-10.*write rate limit" /var/log/messages` on Dom0.
- **Logger**: `wrl-watch-run26.py` (deployed to Saphir `/tmp/`, `setsid nohup`); tracks xenstore write EVs, not the WRL log lines — the authoritative WRL count is the Dom0 `grep -c`.

## Appliance state at end of run

domids: gui=2, eset=4, sys-usb=5, clamav=7 (new). xenstored PID 3704. WRL=6. clamav (dom 7) fresh, sshfs PID 2768 (S-state), mount readable, no D-state head. sys-usb (dom 5) `/dev/sda`+`/dev/sda1` present, `/media/usb/BIOS` remounted (vfat rw). F26-1 E2BIG loop cleared by the forced restart.
