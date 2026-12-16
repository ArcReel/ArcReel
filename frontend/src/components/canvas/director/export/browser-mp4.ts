import { FPS } from "../motion/tracks";

// ISO BMFF, deliberately limited to one constant-rate, non-reordered AVC track.
// One contiguous chunk; no composition offsets, audio, fragments or edit lists.
const u32 = (...values: number[]) => {
  const view = new DataView(new ArrayBuffer(4 * values.length));
  values.forEach((v, i) => view.setUint32(i * 4, v));
  return view.buffer;
};
const box = (name: string, ...parts: BlobPart[]) => {
  const body = new Blob(parts);
  return new Blob([u32(body.size + 8), name, body]);
};
const full = (name: string, ...parts: BlobPart[]) => box(name, u32(0), ...parts);
const matrix = u32(65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30);

function mux(width: number, height: number, config: Uint8Array<ArrayBuffer>, samples: Blob[], keys: number[]) {
  const n = samples.length;
  const ftyp = box("ftyp", "isom", u32(512), "isomiso2avc1mp41");
  const clock = u32(0, 0, FPS, n);
  const mvhd = full("mvhd", clock, u32(65536, 1 << 24, 0, 0), matrix, new Uint8Array(24), u32(2));
  const tkhd = box("tkhd", u32(7, 0, 0, 1, 0, n, 0, 0, 0, 0), matrix, u32(width << 16, height << 16));
  const mdhd = full("mdhd", clock, u32(0x55c40000)); // und
  const hdlr = full("hdlr", u32(0), "vide", u32(0, 0, 0), "Video\0");
  const dinf = box("dinf", full("dref", u32(1), box("url ", u32(1))));
  const avc1 = box("avc1",
    u32(0, 1, 0, 0, 0, 0, (width << 16) | height, 72 << 16, 72 << 16, 0),
    new Uint8Array([0, 1]), new Uint8Array(32), u32(0x0018ffff), box("avcC", config),
  );
  const stbl = box("stbl",
    full("stsd", u32(1), avc1), full("stts", u32(1, n, 1)), full("stss", u32(keys.length, ...keys)),
    full("stsc", u32(1, 1, n, 1)), full("stsz", u32(0, n, ...samples.map((s) => s.size))),
    full("stco", u32(1, ftyp.size + 8)),
  );
  const minf = box("minf", box("vmhd", u32(1, 0, 0)), dinf, stbl);
  const moov = box("moov", mvhd, box("trak", tkhd, box("mdia", mdhd, hdlr, minf)));
  return new Blob([ftyp, box("mdat", ...samples), moov], { type: "video/mp4" });
}

const timestamp = (i: number) => Math.round(i * 1_000_000 / FPS);

/** MediaRecorder uses a realtime clock; only use WebCodecs with explicit timestamps. */
export async function browserMp4(width: number, height: number) {
  if (width % 2 || height % 2 || typeof VideoEncoder === "undefined" ||
    typeof VideoFrame === "undefined" || typeof createImageBitmap === "undefined") return null;
  const config: VideoEncoderConfig = {
    codec: "avc1.42E020", width, height, bitrate: 4_000_000, framerate: FPS,
    avc: { format: "avc" }, latencyMode: "realtime",
  };
  if (!(await VideoEncoder.isConfigSupported(config)).supported) return null;
  const samples: Blob[] = [];
  const keys: number[] = [];
  let size = 0;
  let failed = false;
  let avc: Uint8Array<ArrayBuffer> | undefined;
  const encoder = new VideoEncoder({
    error: () => { failed = true; },
    output(chunk, meta) {
      const description = meta?.decoderConfig?.description;
      if (description) {
        const data = ArrayBuffer.isView(description)
          ? new Uint8Array(description.buffer, description.byteOffset, description.byteLength)
          : new Uint8Array(description);
        if (avc && (avc.length !== data.length || data.some((v, i) => v !== avc![i]))) failed = true;
        avc = data.slice();
      }
      size += chunk.byteLength;
      if (chunk.timestamp !== timestamp(samples.length) || size > 32 * 1024 ** 2) failed = true;
      if (failed) return;
      const payload = new Uint8Array(chunk.byteLength);
      chunk.copyTo(payload);
      samples.push(new Blob([payload]));
      if (chunk.type === "key") keys.push(samples.length);
    },
  });
  const close = () => { if (encoder.state !== "closed") encoder.close(); };
  try {
    encoder.configure(config);
  } catch (error) {
    close();
    throw error;
  }
  return {
    close,
    async add(png: Blob, index: number) {
      const bitmap = await createImageBitmap(png);
      try {
        if (bitmap.width !== width || bitmap.height !== height) throw new Error("PNG size");
        const frame = new VideoFrame(bitmap, {
          timestamp: timestamp(index), duration: timestamp(index + 1) - timestamp(index),
        });
        try {
          encoder.encode(frame, { keyFrame: index % FPS === 0 });
        } finally {
          frame.close();
        }
      } finally {
        bitmap.close();
      }
      if (encoder.encodeQueueSize >= 4) await encoder.flush();
      if (failed) throw new Error("AVC");
    },
    async finish(count: number) {
      await encoder.flush();
      if (failed || !avc?.length || avc[0] !== 1 || keys[0] !== 1 || count !== samples.length) return null;
      return mux(width, height, avc, samples, keys);
    },
  };
}
