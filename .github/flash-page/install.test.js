/* The installer against a stand-in for esptool-js that keeps flash in memory. */
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { install } from "./install.js";

const md5 = (data) => createHash("md5").update(data).digest("hex");
const part = (name, offset, text) => {
  const data = new TextEncoder().encode(text);
  return { name, offset, data, md5: md5(data) };
};
const FILES = [part("bootloader.bin", 0, "boot"), part("launcher.bin", 0x10000, "app")];

function board({ chip = "ESP32-S3", flash = new Map(), corrupt = false } = {}) {
  const seen = { writes: [], rts: [], closed: false };
  class Transport {
    async setRTS(level) { seen.rts.push(level); }
    async disconnect() { seen.closed = true; throw new Error("the board left USB"); }
  }
  class ESPLoader {
    chip = { CHIP_NAME: chip };
    async main() {}
    async flashMd5sum(offset) { return flash.has(offset) ? md5(flash.get(offset)) : "blank"; }
    async writeFlash(options) {
      const [{ address, data }] = options.fileArray;
      assert.equal(options.eraseAll, false);
      assert.deepEqual([options.flashMode, options.flashFreq, options.flashSize], ["keep", "keep", "keep"]);
      seen.writes.push(address);
      flash.set(address, corrupt ? data.slice(1) : data);
    }
  }
  return { seen, run: () => install({}, FILES, () => {}, { ESPLoader, Transport }) };
}

test("writes every part at its offset, then restarts the board", async () => {
  const { seen, run } = board();
  await run();
  assert.deepEqual(seen, { writes: [0, 0x10000], rts: [true, false], closed: true });
});

test("skips a part that is already in flash", async () => {
  const { seen, run } = board({ flash: new Map([[0, FILES[0].data]]) });
  await run();
  assert.deepEqual(seen.writes, [0x10000]);
});

test("fails on a part that did not arrive intact, and does not restart the board", async () => {
  const { seen, run } = board({ corrupt: true });
  await assert.rejects(run(), /bootloader\.bin did not arrive intact/);
  assert.deepEqual([seen.rts, seen.closed], [[], true]);
});

test("writes nothing to another chip", async () => {
  const { seen, run } = board({ chip: "ESP32-C3" });
  await assert.rejects(run(), /ESP32-C3/);
  assert.deepEqual(seen.writes, []);
});
