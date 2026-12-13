#!/bin/bash
# T22 ISP bench: capture RAW + processed pairs from the phone for offline softISP replay.
# Usage: tools/isp-bench/capture-dataset.sh <session-name>   (from the project root)
# Output: .local/isp-bench/data/<session>/<cam>/<cfg>/{proc,raw}-NNNNNN.bin + cam.log + meta.txt
# STATS_WINDOW=native|output (default native): the SwStatsCpu window of the
# libcamera on the phone (output = builds before a047afcf), saved as the
# session's 'stats-window' note for the replay's AWB gain recovery.
set -eu
SES=${1:?session name}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=$ROOT/.local/isp-bench/data/$SES
PH=${ZF9_PHONE:?set ZF9_PHONE to the phone address or SSH host alias}
KH=${ZF9_KNOWN_HOSTS:-/tmp/zf9-kh-$(id -u)}
SSH_OPTS=(-o "UserKnownHostsFile=$KH" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5)
if [[ -n ${ZF9_SSH_KEY:-} ]]; then
    SSH_OPTS+=(-i "$ZF9_SSH_KEY")
fi
PHONE="root@$PH"
mkdir -p "$OUT"
ssh "${SSH_OPTS[@]}" "$PHONE" 'bash -s' <<'REMOTE' > "$OUT/remote.log" 2>&1
set -u
D=/root/isp-bench/cur; rm -rf $D; mkdir -p $D; cd $D
declare -A CAMS=([main]=/base/soc@0/cci@ac15000/i2c-bus@0/camera@29
                 [uw]=/base/soc@0/cci@ac15000/i2c-bus@1/camera@1a
                 [front]=/base/soc@0/cci@ac16000/i2c-bus@0/camera@1a)
mk() { printf 'frames:\n  - 0:\n      ExposureTimeMode: 1\n      ExposureTime: %d\n      AnalogueGainMode: 1\n      AnalogueGain: %s\n' $1 $2 > $3; }
mk 4000 1.0 e4g1.yaml; mk 10000 1.0 e10g1.yaml; mk 20000 1.0 e20g1.yaml; mk 40000 1.0 e40g1.yaml; mk 5000 8.0 e5g8.yaml
for c in main uw front; do
  for cfg in auto e4g1 e10g1 e20g1 e40g1 e5g8; do
    d=$c/$cfg; mkdir -p $d
    s=""; [ $cfg != auto ] && s="--script=$D/$cfg.yaml"
    (cd $d && timeout 60 cam -c ${CAMS[$c]} --stream role=viewfinder,width=1024,height=768,pixelformat=RGB888 \
       --stream role=raw --capture=40 --metadata $s --file=f-#.bin > cam.log 2>&1)
    (cd $d && for f in $(ls f-cam0-stream0-*.bin | head -n -2); do rm -f $f; done
             for f in $(ls f-cam0-stream1-*.bin | head -n -2); do rm -f $f; done
             grep -m1 'configuring streams' cam.log > meta.txt; ls f-*.bin >> meta.txt)
  done
done
date > $D/DONE
REMOTE
# rsync's remote-shell parser uses doubled single quotes inside quoted arguments.
RSYNC_SSH=ssh
for opt in "${SSH_OPTS[@]}"; do
    RSYNC_SSH+=" '${opt//\'/\'\'}'"
done
rsync -a -e "$RSYNC_SSH" "$PHONE:/root/isp-bench/cur/" "$OUT" 2>/dev/null || \
    scp -r -q "${SSH_OPTS[@]}" "$PHONE:/root/isp-bench/cur/." "$OUT/"
date '+%F %T %Z' > "$OUT/host-time.txt"
echo "${STATS_WINDOW:-native}" > "$OUT/stats-window"
du -sh "$OUT"; ls "$OUT"/*/ | head -30
