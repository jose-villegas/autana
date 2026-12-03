/* Writes a published build to the board with Espressif's esptool-js. */
import { ESPLoader, Transport } from "esptool-js";

const CHIP = "ESP32-S3";
const RESET_PULSE_MS = 100;

/* `files` are the manifest's parts with their bytes as `data`. `report` gets
 * a line of text and, while writing, the fraction done. A part already in
 * flash is skipped, so a second try resumes an interrupted one. */
export async function install(port, files, report, esptool = { ESPLoader, Transport }) {
  const transport = new esptool.Transport(port);
  try {
    report("Connecting to the board…");
    // 115200 is the ROM's rate; any other makes esptool-js reopen the port.
    const loader = new esptool.ESPLoader({ transport, baudrate: 115200 });
    await loader.main();
    if (loader.chip.CHIP_NAME !== CHIP) {
      throw new Error(`This is an ${loader.chip.CHIP_NAME}; the firmware is for the ${CHIP}.`);
    }
    const total = files.reduce((sum, file) => sum + file.data.length, 0);
    let done = 0;
    for (const { name, offset, md5, data } of files) {
      report(`Checking ${name}…`, done / total);
      if ((await loader.flashMd5sum(offset, data.length)) !== md5) {
        // "keep" leaves the flash mode, speed and size the build set.
        await loader.writeFlash({
          fileArray: [{ data, address: offset }],
          flashMode: "keep",
          flashFreq: "keep",
          flashSize: "keep",
          eraseAll: false,
          compress: true,
          reportProgress: (_, sent, size) =>
            report(`Writing ${name}…`, (done + (sent / size) * data.length) / total),
        });
        if ((await loader.flashMd5sum(offset, data.length)) !== md5) {
          throw new Error(`${name} did not arrive intact.`);
        }
      }
      done += data.length;
    }
    report("Restarting the board…", 1);
    // esptool-js 0.7.1 only releases RTS in its hard reset, so assert it here.
    await transport.setRTS(true);
    await new Promise((resolve) => setTimeout(resolve, RESET_PULSE_MS));
    await transport.setRTS(false);
  } finally {
    // The board leaves USB for a moment as it boots, so closing may fail.
    await transport.disconnect().catch(() => {});
  }
}
