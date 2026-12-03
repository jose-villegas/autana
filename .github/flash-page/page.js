/* The flash page: installs the build in manifest.json over the USB route the
 * visitor picks. The route is never guessed: a tablet showing the desktop site
 * looks like a computer, and has Web Serial that lists no wired board. */
import { UsbSerialPort } from "esp-web-tools/dist/util/usb-serial/port.js";
import { createCdcAcmDriver } from "esp-web-tools/dist/util/usb-serial/cdc-acm.js";
import { install } from "./install.js";

const ESPRESSIF_USB = 0x303a;
const $ = (id) => document.getElementById(id);
const hex = (n) => n.toString(16).padStart(4, "0");

function report(text, fraction) {
  $("status").textContent = text;
  $("progress").hidden = fraction === undefined;
  $("progress").value = fraction ?? 0;
}

function log(line) {
  console.info(line);
  $("log").textContent += `${line}\n`;
}

async function webUsb(filters) {
  const device = await navigator.usb.requestDevice({ filters });
  const classes = device.configurations.flatMap((c) => c.interfaces.map((i) => i.alternates[0].interfaceClass));
  log(`picked ${hex(device.vendorId)}:${hex(device.productId)} ${device.productName ?? ""}, interface classes ${classes}`);
  return new UsbSerialPort(device, createCdcAcmDriver);
}

const ROUTES = {
  usb: { name: "WebUSB", api: "usb", port: () => webUsb([{ vendorId: ESPRESSIF_USB }]) },
  any: { name: "WebUSB, every device", api: "usb", port: () => webUsb([]) },
  serial: { name: "Web Serial", api: "serial",
            port: () => navigator.serial.requestPort({ filters: [{ usbVendorId: ESPRESSIF_USB }] }) },
};

async function download(part) {
  const response = await fetch(part.path);
  if (!response.ok) {
    throw new Error(`Could not download ${part.path}. Reload the page and try again.`);
  }
  return { ...part, data: new Uint8Array(await response.arrayBuffer()) };
}

async function run(files, route) {
  log(`route: ${route.name}`);
  const buttons = Object.keys(ROUTES).map($).filter((button) => !button.disabled);
  let lock;
  try {
    const port = await route.port();
    buttons.forEach((button) => (button.disabled = true));
    lock = await navigator.wakeLock?.request("screen").catch(() => undefined);
    await install(port, files, (text, fraction) => report(`${route.name}: ${text}`, fraction));
    log("installed");
    report("✅ Installed. The board is starting.");
  } catch (error) {
    const reason = `${error.name ?? "Error"}: ${error.message ?? error}`;
    log(reason);
    report(`❌ ${route.name}: ${reason}`);
  } finally {
    await lock?.release();
    buttons.forEach((button) => (button.disabled = false));
  }
}

async function main() {
  log(`WebUSB ${"usb" in navigator ? "yes" : "no"}, Web Serial ${"serial" in navigator ? "yes" : "no"}`);
  log(navigator.userAgent);
  // The user agent string hides the exact versions.
  const { fullVersionList, platform, platformVersion, model } =
    (await navigator.userAgentData?.getHighEntropyValues(["fullVersionList", "platformVersion", "model"])) ?? {};
  log(`${fullVersionList?.map((b) => `${b.brand} ${b.version}`).join(", ")}; ${platform} ${platformVersion} ${model}`);
  if (!("usb" in navigator) && !("serial" in navigator)) {
    report("This browser can't reach USB devices. Open this page in Chrome, on Android or a computer.");
    return;
  }
  const manifest = await (await fetch("manifest.json", { cache: "no-store" })).json();
  $("commit").textContent = manifest.commit.slice(0, 9);
  $("commit").href = `https://github.com/jose-villegas/autana/commit/${manifest.commit}`;
  $("subject").textContent = manifest.subject;
  report("Downloading the firmware…");
  // The port picker must open within seconds of the tap, so all is loaded first.
  const files = await Promise.all(manifest.parts.map(download));
  report("Ready. Plug the board in and pick a button.");
  for (const [id, route] of Object.entries(ROUTES)) {
    $(id).disabled = !(route.api in navigator);
    $(id).onclick = () => run(files, route);
  }
}

main().catch((error) => report(`❌ ${error.message}`));
