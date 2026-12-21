import { request as httpRequest } from "node:http";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { LOCAL_APP_SCHEME } from "../shared/desktop-bridge";

export function trustedLocalURL(value: string) {
  try {
    const url = new URL(value);
    return (
      url.protocol === LOCAL_APP_SCHEME + ":" &&
      url.host === "local" &&
      !url.username &&
      !url.password
    );
  } catch {
    return false;
  }
}
const hopHeaders = new Set([
  "connection",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
]);

export async function localProxy(
  request: Request,
  port?: number,
): Promise<Response> {
  if (!trustedLocalURL(request.url)) return new Response(null, { status: 404 });
  if (!port) return new Response(null, { status: 503 });
  const { pathname, search } = new URL(request.url);
  const headers = new Headers(request.headers);
  for (const key of hopHeaders) headers.delete(key);
  headers.set("host", "127.0.0.1:" + port);
  headers.set("accept-encoding", "identity");
  return new Promise((resolve) => {
    const upstream = httpRequest(
      {
        hostname: "127.0.0.1",
        port,
        path: pathname + search,
        method: request.method,
        headers: Object.fromEntries(headers),
      },
      (res) => {
        const outgoing = new Headers();
        for (let i = 0; i < res.rawHeaders.length; i += 2) {
          const name = res.rawHeaders[i];
          if (!hopHeaders.has(name.toLowerCase()))
            outgoing.append(name, res.rawHeaders[i + 1]);
        }
        const status = res.statusCode ?? 502;
        const empty =
          request.method === "HEAD" || [204, 205, 304].includes(status);
        if (empty) res.resume();
        resolve(
          new Response(
            empty ? null : (Readable.toWeb(res) as ReadableStream<Uint8Array>),
            { status, headers: outgoing },
          ),
        );
      },
    );
    const abort = () => upstream.destroy(new Error("Request aborted"));
    upstream.on("error", () => resolve(new Response(null, { status: 502 })));
    upstream.once("close", () =>
      request.signal.removeEventListener("abort", abort),
    );
    if (request.signal.aborted) {
      abort();
      return;
    }
    request.signal.addEventListener("abort", abort, { once: true });
    if (request.body) void pipeline(request.body, upstream).catch(abort);
    else upstream.end();
  });
}
