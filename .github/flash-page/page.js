/* The flash page: one button that installs the build in manifest.json. */
import { requestSerialPort, isSerialSupported, preloadSerialSupport } from "esp-web-tools/dist/util/serial.js";
import { install } from "./install.js";

const ESPRESSIF_USB = 0x303a;
const $ = (id) => document.getElementById(id);

function report(text, fraction) {
  $("status").textContent = text;
  $("progress").hidden = fraction === undefined;
  $("progress").value = fraction ?? 0;
}

async function download(part) {
  const response = await fetch(part.path);
  if (!response.ok) {
    throw new Error(`Could not download ${part.path}. Reload the page and try again.`);
  }
  return { ...part, data: new Uint8Array(await response.arrayBuffer()) };
}

async function run(files, requestPort) {
  let port;
  try {
    port = await requestPort();
  } catch (error) {
    report(error.name === "NotFoundError" ? "No device was picked." : `Could not open USB: ${error.message}`);
    return;
  }
  document.querySelectorAll("button").forEach((button) => (button.disabled = true));
  const lock = await navigator.wakeLock?.request("screen").catch(() => undefined);
  try {
    await install(port, files, report);
    report("✅ Installed. The board is starting.");
  } catch (error) {
    console.error(error);
    report(`❌ Not installed: ${error.message ?? error} Put the board in download mode (below) and tap Install again.`);
  } finally {
    await lock?.release();
    document.querySelectorAll("button").forEach((button) => (button.disabled = false));
  }
}

async function main() {
  if (!isSerialSupported()) {
    report("This browser can't reach USB devices. Open this page in Chrome, on Android or a computer.");
    return;
  }
  // The port picker must open within seconds of the tap, so all is loaded first.
  preloadSerialSupport();
  const manifest = await (await fetch("manifest.json", { cache: "no-store" })).json();
  $("commit").textContent = manifest.commit.slice(0, 9);
  $("commit").href = `https://github.com/jose-villegas/autana/commit/${manifest.commit}`;
  $("subject").textContent = manifest.subject;
  report("Downloading the firmware…");
  const files = await Promise.all(manifest.parts.map(download));
  report("Ready. Plug the board in and tap Install.");
  $("install").disabled = false;
  $("install").onclick = () => run(files, requestSerialPort);
  // On Android the button uses WebUSB; a few devices list the board only here.
  if (/Android/.test(navigator.userAgent) && "serial" in navigator && "usb" in navigator) {
    $("other").hidden = false;
    $("other").onclick = () =>
      run(files, () => navigator.serial.requestPort({ filters: [{ usbVendorId: ESPRESSIF_USB }] }));
  }
}

main().catch((error) => report(`❌ ${error.message}`));
