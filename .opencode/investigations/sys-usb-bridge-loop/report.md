# Investigation: sys-usb mosquitto bridge loop after DomU reboot (READ-ONLY diagnosis)

Repo state: ed93f74. No code modified.

## Symptom
On sys-usb, after a DomU reboot, the local mosquitto bridge `safecor-sys-usb-bridge`
reconnects to 127.0.0.1:18860 in a ~60-61s cycle + 6-20s backoff, indefinitely.
TCP side connects (socat accepts), no CONNACK, no "Connection refused", no auth errors.
mosquitto PID stable. Dom0 broker shows "New connection from /tmp/mqtt-sys-usb.sock:0"
cycling with "exceeded timeout" (+30s) and "connection closed by client" (+29s).

## Chain (file:line)
- DomU broker: setup-vchan.sh:100-109 generates /usr/lib/safecor/etc/mosquitto.conf
  (connection safecor-sys-usb-bridge -> address 127.0.0.1:18860, notifications false,
  NO keepalive line -> bridge default K=60).
- socat: setup-vchan.sh:90-94 `TCP-LISTEN:18860,bind=127.0.0.1,fork,reuseaddr`
  EXEC `vchan-socket-proxy -m client 0 /local/domain/system/vchan/sys-usb/msg -`
  => one fresh vchan client child per TCP connection (re-reads ring-ref each attempt).
- Dom0 server: create-vchan-tunnels.py:123-145 spawns `vchan-socket-proxy -m server
  <domid> <path> /tmp/mqtt-sys-usb.sock`; returns None if socket missing (:126-127);
  discovery loop :202-269 (stop old domid :228-234, start new :237-246,
  "No mosquitto listener" log :247-257); reap/restart :158-183; poll 1s :32.
- /tmp/mqtt-sys-usb.sock created by Dom0 mosquitto: conf/mosquitto.conf:13 include_dir
  + generate-mosquitto-listeners.py:23,37 (`listener 0 /tmp/mqtt-{name}.sock`).
- DomU boot waits: domid <=30s (setup-vchan.sh:37-46), ring-ref <=15s then "starting
  clients anyway" (:54-63), broker sock <=10s (:120-130). initd always eend 0
  (setup-vchan.initd:21-22).

## vchan-socket-proxy semantics (Xen stable-4.19, upstream fetch)
Client mode: connect_vchan() xs_watch(path) + @releaseDomain, loops libxenvchan_client_init;
exits only if PEER domid is ESRCH/dying. Peer domid hardcoded 0 (Dom0) in the EXEC line
=> never ESRCH => stale/absent ring = infinite SILENT HANG (no EOF). Path node entirely
missing => xs_watch fails => immediate exit (fast churn, does NOT match 60s cycle).
Server mode: dials the UNIX socket ONLY when a vchan client connects (vsp.c usage :71-72)
=> a Dom0 "New connection from /tmp/mqtt-sys-usb.sock:0" PROVES a DomU vchan client
reached the Dom0 server (control plane OK); it does NOT prove any MQTT byte flowed.
Server connect_socket failure on client connect => server exits => reap loop (fast churn).

## Update 2 - field logs after DomU reboot
20:40:31 stop vchan servers domid=5 (msg/input/tty); 20:40:33 self-heal "domid 5 -> 8"
+ "vchan server started: domid=8 channel=msg sock=/tmp/mqtt-sys-usb.sock"; 20:40:42
mosquitto "New connection from /tmp/mqtt-sys-usb.sock:0"; 20:41:12 "disconnected:
exceeded timeout" + immediate reconnection; 20:41:41 "disconnected: connection closed
by client". DomU bridge loop continues (~61s + 6-20s backoff).

### Hypothesis status
- H1 REFUTED: self-heal restarted the server (domid 5->8), server started, connections
  reached the Dom0 broker (create-vchan-tunnels.py:158-269 + field logs).
- H2 REFUTED: a stale ring-ref hang would leave silent hung DomU proxy children and NO
  Dom0 broker connection; the Dom0 broker DID get connections via the new server.
- H3 downgraded: broker accepts and logs connections; whether it ever reads a CONNECT
  is the open question (test 1 below).
- H4 (primary): forward data loss - the bridge's CONNECT never reaches the Dom0 broker;
  vchan control connects (hence "New connection") but bytes are lost. mosquitto has NO
  CONNACK-wait timeout, so one attempt would hang forever; the observed ~61s DomU cycle
  means the TCP is torn down every cycle (proxy/broker teardown chain).
- H5: return-path loss (Dom0->DomU): Dom0 would see the client, send CONNACK, then
  expire it at 1.5*60=90s - does NOT match the observed +30s rhythm => weak.
- H6: Dom0 proxy cannot dial /tmp/mqtt-sys-usb.sock (perms/stale) => exit => ~1s churn
  via reap/restart (create-vchan-tunnels.py:158-183) => contradicts stable Dom0 rhythm.
- H7: the Dom0 ~30s rhythm is an INDEPENDENT loop: lib MQTT clients (keepalive=30,
  reconnect_on_failure=True, _mqtt_client.py:117,130,133) churning on the sys-usb
  socket, unrelated to the bridge. 1.5*30=45s expiry; reconnect churn matches the
  "New connection -> timeout -> reconnect" pattern.

### mosquitto semantics (Alpine ships 2.1.4; verified on 2.1.1 sources)
- "exceeded timeout" = MOSQ_ERR_KEEPALIVE (loop.c:332-333); "connection closed by
  client" = MOSQ_ERR_CONN_LOST (loop.c:326-327).
- Expiry = 1.5x keepalive after last packet: calc_index = last_msg_in + keepalive*3/2
  (keepalive.c:69-73), slot scan + check (keepalive.c:140-177).
- Bridges are EXCLUDED from keepalive tracking (keepalive.c:126-130 `if(context->bridge)
  return`) => the DomU broker never keepalive-kills its own bridge.
- Disconnect log id = clientid, falling back to the socket address when the client sent
  no clientid (loop.c:311-315) => check whether raw "disconnected:" lines show
  "safecor-sys-usb-bridge" or "/tmp/mqtt-sys-usb.sock:0".
- Bridge defaults: keepalive=60, backoff base 5s random-grown to cap (conf.c:1738-1745;
  bridge.c:925-964) => matches the DomU ~61s + 6-20s backoff rhythm.

## _xenstore.py:334
Added second __log_token_error call inside __sync_watches; inert logging, no control-flow
change; create-vchan-tunnels.py never uses watch/monitor => path not exercised. Unrelated.
Cleanup candidate only (separate issue/commit per project rules).

## Field tests (updated, ordered by discriminating power)
1. Dom0: `grep "safecor-sys-usb-bridge" /var/log/messages | tail` + inspect the full
   "disconnected:" line (clientid vs socket address).
   Name absent => bridge CONNECT never reached Dom0 (H4/H6). Name present + timeout =>
   return-path loss (H5); the 90s-vs-30s timing then discriminates.
2. DomU: `mosquitto_pub -h 127.0.0.1 -p 18860 -t vchan-probe -m hi -d -V 5`
   (direct to the bridge port, bypasses the DomU broker).
   CONNACK received => vchan data plane healthy end-to-end => problem is in the DomU
   broker/bridge state. Hang => bytes lost after vchan connect (H4).
3. DomU: `pgrep -fa vchan-socket-proxy | wc -l` twice ~2 min apart during the loop.
   Count grows per retry => hung proxy children leaking (stale-ring/hang path).
   Stable => children recycled (teardown chain works).
4. Dom0: `logread | grep -E "vchan server exited|xs_watch"; ls -l /tmp/mqtt-sys-usb.sock`
   => "exited" churn => H7; socket missing => listener generation problem;
   duplicate servers for the same channel => discovery-loop defect.

## Next step
Run tests 1-2 first (one command each; they split forward vs return path). No code changes.
