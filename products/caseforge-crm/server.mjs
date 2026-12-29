
import { createServer } from "node:http";
import next from "next";
import { parseListenArgs, pinForwardedFor } from "./lib/forwardedFor.mjs";

const { hostname, port } = parseListenArgs(process.argv.slice(2));
const app = next({ dev: false, hostname, port, dir: import.meta.dirname });
const handle = app.getRequestHandler();
await app.prepare();
createServer((req, res) => {
  pinForwardedFor(req);
  handle(req, res);
}).listen(port, hostname, () => console.log(`caseforge-client-viewer listening on http://${hostname}:${port}`));
