# Scene Viewer

The development app answers the [live scene protocol](../../../../docs/tools/Live-Scene-Protocol.md).
The host enters it with `OPEN Scene Viewer`. The `autana r3d live` command does
this for a flash open or a pack upload.

`tools/cornell.py --out DIR` makes three unlit box packs with the normal
mesh importer and pack writer. Run `tools/board_proof.sh` under a held board
with that pack directory and `--out PATH` to collect the device times and
screenshots alongside the log.
