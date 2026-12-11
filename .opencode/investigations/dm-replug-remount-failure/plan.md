# Plan

## Investigation steps

| # | Step | Status | Notes |
|---|------|--------|-------|
| 1 | Reuse prior investigations (`usb-replug-sshfs-stale`, `disk-state-dm-remount-contract`) for established facts | DONE | mdev hook behavior, channel persistence, DISK_STATE contract, no `reconnect`, channel-identity monitor does not fire on plain replug |
| 2 | Confirm the #279 fix is in the current tree | DONE | `DirectMountManager` subscribes to `Topics.DISK_STATE` (line 292), `__on_disk_state` (311), `__process_disk_events` (512), worker processes disk events (491) |
| 3 | Confirm the mdev hook does NOT tear down the SFTP vchan channel on USB events | DONE | no xenstore operations in the hook; the channel persists across USB unplug/replug |
| 4 | Read `start_sftp_channel` / `stop_sftp_channel` in `_sys_usb_controller.py` | DONE | see findings §3 |
| 5 | Read the channel supervisor reconciliation loop (`__channel_supervisor`, `__reconcile_channels`, `__is_channel_alive`, `__check_direct_mount_ready`, `__update_cached_domids`, `__read_cached_domid`) | DONE | see findings §4 |
| 6 | Read the client-side mount mechanics (`__mount_locked`, `__watchdog`, `__sshfs_opts`, `__generate_vchan_script`, `__kill_sshfs_for_identity_change`) | DONE | see findings §5 |
| 7 | Read the architecture docs (`direct-usb-mount.md`, `vchan-tunnel-manager.md`) | DONE | see findings §6 |
| 8 | Form updated hypotheses for the crash loop (replacing old H1–H4) | DONE | see hypotheses.md |
| 9 | Analyze the 4–5 ms gap against the exact control flow | DONE | see findings §7 |
| 10 | Reconcile the two logs (10:11 XenStore EBADF + 10:36 remount loop) | DONE | see findings §8 |
| 11 | Write all investigation artifacts | DONE | objective.md, plan.md, hypotheses.md, findings.md, report.md |
| 12 | Identify EXACT appliance log data needed to confirm the root cause | DONE | see report.md §9 |
| 13 | Return concise summary to parent session | DONE | — |

## Current status

All steps complete. The investigation has identified the most likely root cause
(a feedback loop between the DomU's 2 s remount cycle and the sys-usb channel
supervisor's 5 s restart cycle, combined with the vchan server's single-connection
design) and the key unknown (whether the vchan-socket-proxy server exits on client
disconnect). The exact appliance log data needed to confirm the root cause is
identified in `report.md` §9.

## Final status

- **Investigation status**: `COMPLETED` (diagnosis + fix design).
- **Root cause status**: **CONFIRMED** — the orphaned `vchan-socket-proxy` leak
  (H7): the unmount/remount/service-stop paths kill only the sshfs process, not its
  `vchan-socket-proxy` child, which holds the single-connection vchan channel and
  blocks every subsequent remount. Confirmed by the decisive experiment (kill
  orphans + start service → the mount works; replug → the loop resumes).
- **Fix design**: `start_new_session=True` (already in place) +
  `os.killpg(os.getpgid(sshfs_pid), SIGKILL)` on unmount/remount/service-stop
  (decisive SIGKILL per the design constraint), plus a lazy-umount fallback in
  `__unmount` for the FUSE mount state after SIGKILL. See `report.md` §7. No product
  code changes made (diagnosis only).
