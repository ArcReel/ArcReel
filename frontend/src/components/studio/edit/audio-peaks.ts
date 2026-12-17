// Keep only maxima, never decoded buffers. Cap a long music bed at 1 MiB.
interface Envelope {
  peaks: Float32Array;
  rate: number;
}

async function envelope(buffer: AudioBuffer): Promise<Envelope> {
  const stride = Math.max(1, Math.floor(buffer.sampleRate / 500), Math.ceil(buffer.length / 262144));
  const peaks = new Float32Array(Math.ceil(buffer.length / stride));
  let max = 0;
  for (let channel = 0; channel < buffer.numberOfChannels; channel++) {
    const samples = buffer.getChannelData(channel);
    for (let i = 0; i < peaks.length; i++) {
      let peak = peaks[i];
      const end = Math.min((i + 1) * stride, samples.length);
      for (let j = i * stride; j < end; j++) peak = Math.max(peak, Math.abs(samples[j]));
      peaks[i] = peak;
      max = Math.max(max, peak);
      if (i % 8192 === 8191) await new Promise(resolve => setTimeout(resolve, 0));
    }
  }
  if (max) for (let i = 0; i < peaks.length; i++) peaks[i] /= max;
  return { peaks, rate: buffer.sampleRate / stride };
}

const FAILURE_TTL_MS = 15_000;
const cache = new Map<string, { data: Envelope | undefined; expiresAt: number }>();
const pending = new Map<string, Promise<Envelope | undefined>>();
const queue: (() => void)[] = [];
let available = 2;
let decoder: OfflineAudioContext | undefined;

function createDecoder() {
  try {
    return new OfflineAudioContext(1, 1, 8000);
  } catch {
    return new OfflineAudioContext(1, 1, 44100);
  }
}

async function decode(url: string) {
  if (available) available--;
  else await new Promise<void>(resolve => queue.push(resolve));
  try {
    // No playback device or user gesture required.
    decoder ??= createDecoder();
    const response = await fetch(url);
    if (!response.ok) return;
    return await envelope(await decoder.decodeAudioData(await response.arrayBuffer()));
  } catch {
    // Preview playback may still work for a format the decoder cannot read.
    return;
  } finally {
    const next = queue.shift();
    if (next) next();
    else available++;
  }
}

export function audioPeaks(url: string) {
  const hit = cache.get(url);
  if (hit && hit.expiresAt > Date.now()) {
    cache.delete(url);
    cache.set(url, hit);
    return Promise.resolve(hit.data);
  }
  let job = pending.get(url);
  if (!job) {
    job = decode(url).then(result => {
      cache.set(url, { data: result, expiresAt: result ? Infinity : Date.now() + FAILURE_TTL_MS });
      if (cache.size > 48) cache.delete(cache.keys().next().value!);
      return result;
    }).finally(() => pending.delete(url));
    pending.set(url, job);
  }
  return job;
}

export function waveform({ peaks, rate }: Envelope, start: number, duration: number, bars: number) {
  let path = "";
  for (let i = 0; i < bars; i++) {
    const first = Math.max(0, Math.floor((start + duration * i / bars) * rate));
    const end = Math.min(peaks.length, Math.ceil((start + duration * (i + 1) / bars) * rate));
    let peak = 0;
    for (let j = first; j < end; j++) peak = Math.max(peak, peaks[j]);
    const h = Math.max(0.5, Math.round(peak * 10));
    path += `M${i * 3 + 1} ${10 - h}v${2 * h}`;
  }
  return path;
}
