
export function pinForwardedFor(req) {
  const peer = req.socket?.remoteAddress ?? "";
  if (peer) req.headers["x-forwarded-for"] = peer;
  else delete req.headers["x-forwarded-for"];
}

export function parseListenArgs(argv, env = process.env) {
  let hostname = "127.0.0.1";
  let port = Number(env.PORT) || 3000;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "-H" || arg === "--hostname") hostname = argv[++i] ?? hostname;
    else if (arg === "-p" || arg === "--port") port = Number(argv[++i]) || port;
  }
  return { hostname, port };
}
