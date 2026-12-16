// Disposable P0 stage. All portraits, interiors and mannequins are drawn locally.
import * as T from "./three.module.js";

function illustration(name) {
  const canvas = document.createElement("canvas");
  canvas.width = name === "studio" ? 1024 : 640;
  canvas.height = name === "studio" ? 576 : 800;
  const ctx = canvas.getContext("2d");
  const ink = "#25202c";
  const cream = "#f6e7ca";
  const gold = "#eab050";
  const rect = (color, x, y, w, h) => {
    ctx.fillStyle = color;
    ctx.fillRect(x, y, w, h);
  };
  const oval = (color, x, y, w, h) => {
    ctx.beginPath();
    ctx.ellipse(x, y, w, h, 0, 0, Math.PI * 2);
    ctx.fillStyle = color;
    ctx.fill();
  };
  const path = (color, d) => {
    ctx.fillStyle = color;
    ctx.fill(new Path2D(d));
  };
  if (name === "studio") {
    rect("#b96144", 0, 0, 1024, 576);
    rect("#783a38", 0, 382, 1024, 50);
    rect("#493441", 0, 432, 1024, 144);
    for (const x of [205, 512, 819]) {
      oval(ink, x, 185, 121, 124);
      rect(ink, x - 121, 185, 242, 171);
      oval("#f5cd85", x, 185, 108, 111);
      rect("#f5cd85", x - 108, 185, 216, 158);
      rect("#df9563", x - 108, 254, 216, 89);
      rect(ink, x - 5, 70, 10, 278);
      rect(ink, x - 113, 179, 226, 9);
      rect("#633339", x - 135, 354, 270, 12);
      ctx.save();
      ctx.translate(x, 0);
      path("#a66149", "M-100 432H100L-40 576H-306Z");
      ctx.restore();
    }
    path(ink, "M80 508L156 202H169L255 508H239L164 259L97 508Z");
    rect(ink, 87, 237, 161, 161);
    rect(cream, 96, 245, 143, 138);
    oval("#db6a42", 168, 307, 43, 43);
    path("#664455", "M96 381V352L148 322L185 353L239 320V381Z");
    rect(ink, 830, 361, 164, 116);
    for (let i = 0; i < 3; i++) rect("#965249", 837, 369 + i * 34, 150, 27);
    oval("#513241", 920, 329, 26, 35);
    return canvas;
  }
  const lin = name === "lin",
    gu = name === "gu";
  const skin = lin ? "#e3a477" : gu ? "#955436" : "#c7865f";
  const hair = lin ? ink : gu ? "#fff5de" : "#632f28";
  const coat = lin ? "#dfc29b" : gu ? "#463052" : "#8e233b";
  rect("#efe2ca", 0, 0, 640, 800);
  oval("#e9ca95", 320, 333, 256, 257);
  if (lin) path(hair, "M157 418Q149 109 317 113Q501 89 478 420Q328 471 157 418Z");
  if (name === "su") oval(hair, 342, 113, 84, 81);
  oval(hair, 320, 254, 146, 145);
  oval(skin, 193, 309, 24, 38);
  oval(skin, 446, 309, 24, 38);
  rect(skin, 266, 370, 108, 165);
  path("#753d35", "M266 404H374L266 488Z");
  path(skin, "M199 262Q196 149 316 152Q447 151 441 277L432 356Q402 436 323 455Q250 435 207 355Z");
  if (gu) {
    for (let i = 0; i < 8; i++) oval(hair, 206 + i * 32, 212 - 44 * Math.sin((i * Math.PI) / 7), 35, 42);
  } else {
    path(hair, "M185 302Q163 120 321 119Q467 111 455 290Q402 261 362 188Q315 255 185 302Z");
  }
  for (const x of [263, 378]) {
    oval(ink, x, 285, 35, 6);
    oval("#fff0d7", x, 310, 24, 9);
    oval(ink, x, 309, 10, 11);
    oval(cream, x + 3, 305, 3, 3);
    if (gu) {
      ctx.lineWidth = 7;
      ctx.strokeStyle = ink;
      ctx.beginPath();
      ctx.arc(x, 311, 46, 0, Math.PI * 2);
      ctx.stroke();
    }
  }
  if (gu) rect(ink, 308, 308, 25, 7);
  if (name === "su") {
    oval(gold, 189, 352, 12, 21);
    oval(gold, 450, 352, 12, 21);
  }
  path("#944834", "M318 303L301 354L337 354Z");
  path(gu ? ink : "#9a2e31", "M283 385Q313 371 357 383Q324 410 283 385Z");
  path(coat, "M23 800L71 584Q85 545 261 488L322 523L375 488Q553 546 570 584L619 800Z");
  if (gu || lin) {
    path(cream, "M259 480L320 513L377 480L322 737Z");
    path(
      gu ? "#654573" : "#c29772",
      "M265 465L185 545L220 565L187 597L322 741L450 593L420 565L451 546L374 465L321 702Z",
    );
    if (gu) path("#9d3644", "M296 521H344L331 553L345 618L322 700L300 618L311 553Z");
    else path("#c5342d", "M206 440Q328 499 430 436L423 514L356 536L398 774L304 740L296 538L215 520Z");
  } else {
    path(skin, "M253 490L320 508L386 490L320 591Z");
    oval(gold, 320, 616, 14, 17);
  }
  return canvas;
}

function mannequin(hex) {
  const root = new T.Group();
  const material = new T.MeshStandardMaterial({ color: hex, roughness: 0.88 });
  const part = (shape, x, y, z, w, h, d) => {
    const mesh = new T.Mesh(shape, material);
    mesh.position.set(x, y, z);
    mesh.scale.set(w, h, d);
    root.add(mesh);
    return mesh;
  };
  const ball = new T.SphereGeometry(1, 28, 20);
  const limb = new T.CapsuleGeometry(0.5, 1, 6, 16);
  part(ball, 0, 1.64, 0, 0.139, 0.17, 0.145);
  part(ball, 0, 1.62, 0.135, 0.035, 0.043, 0.054);
  part(limb, 0, 1.47, 0, 0.139, 0.135, 0.14);
  part(ball, 0, 1.2, 0, 0.224, 0.292, 0.14);
  part(ball, 0, 0.94, 0, 0.2, 0.178, 0.14);
  for (const s of [-1, 1]) {
    part(limb, 0.109 * s, 0.691, 0, 0.175, 0.267, 0.178);
    part(limb, 0.109 * s, 0.292, 0, 0.137, 0.237, 0.143);
    part(ball, 0.109 * s, 0.058, 0.048, 0.077, 0.058, 0.143);
    part(limb, 0.234 * s, 1.195, 0, 0.136, 0.209, 0.14).rotation.z = s * 0.155;
    part(limb, 0.256 * s, 0.912, 0.061, 0.11, 0.19, 0.11).rotation.x = -0.43;
    part(ball, 0.256 * s, 0.748, 0.14, 0.051, 0.095, 0.065);
  }
  return root;
}

function camera({ position, target, fov }, aspect) {
  const cam = new T.PerspectiveCamera(fov, aspect, 0.05, 60);
  cam.position.set(...position);
  cam.lookAt(...target);
  return cam;
}

// The illustrated studio has a floor starting at y=432. Its horizon is an explicit
// composition choice, not an estimate from the wall/floor boundary.
function groundedCamera(shot, { fov, horizonY, farFootY, height }) {
  const eye = shot.camera.position[1];
  const farZ = Math.min(...Object.values(shot.actors).map(([, z]) => z));
  const focal = height / (2 * Math.tan(T.MathUtils.degToRad(fov / 2)));
  const pitch = (height / 2 - horizonY) / focal;
  // Invert the perspective projection of the farthest actor's ground point.
  const distance = (eye * (focal - pitch * (farFootY - height / 2))) / (farFootY - horizonY);
  const z = farZ + distance;
  return { position: [0, eye, z], target: [0, eye - pitch * z, 0], fov };
}

function projectedGround(cam, actors, width, height) {
  const screen = (v) => ({ x: ((1 + v.x) * width) / 2, y: ((1 - v.y) * height) / 2 });
  const horizon = new T.Vector4(0, 0, -1, 0)
    .applyMatrix4(cam.matrixWorldInverse)
    .applyMatrix4(cam.projectionMatrix);
  return {
    horizonY: screen(horizon.divideScalar(horizon.w)).y,
    feet: Object.fromEntries(
      Object.entries(actors)
        .filter(([, body]) => body.visible)
        .map(([id, body]) => [id, screen(body.position.clone().project(cam))]),
    ),
  };
}

function measure(canvas, depth) {
  const context = canvas.getContext("2d");
  const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
  const values = { lin: { count: 0, x: 0 }, gu: { count: 0, x: 0 }, su: { count: 0, x: 0 } };
  let visible = 0,
    covered = 0,
    spill = 0;
  const sums = new Map();
  for (let i = 0; i < pixels.length; i += 4) {
    const r = pixels[i],
      g = pixels[i + 1],
      b = pixels[i + 2];
    const actor =
      b > g + 28 && b > r + 28
        ? values.lin
        : r > g + 28 && r > b + 28
          ? values.gu
          : g > r + 28 && g > b + 20
            ? values.su
            : null;
    if (actor) {
      actor.count++;
      actor.x += (i / 4) % canvas.width;
      visible++;
      if (depth) {
        if (depth[i] > 0) covered++;
        sums.set(actor, (sums.get(actor) ?? 0) + depth[i]);
      }
    } else if (depth && depth[i] > 0) {
      spill++;
    }
  }
  if (depth) {
    return {
      // An over-the-shoulder foreground actor can cover either upper corner.
      background: depth[Math.floor(canvas.width / 2) * 4],
      coverage: covered / visible,
      spill: spill / visible,
      ...Object.fromEntries(
        Object.entries(values).map(([name, actor]) => [
          name,
          (sums.get(actor) ?? 0) / Math.max(actor.count, 1),
        ]),
      ),
    };
  }
  for (const actor of Object.values(values)) actor.x /= Math.max(1, actor.count);
  return values;
}

export async function render(canvas, spec) {
  const context = canvas.getContext("webgl2", { antialias: true });
  if (!context) return { status: "no-webgl2" };
  const debug = context.getExtension("WEBGL_debug_renderer_info");
  const stats = {
    renderer: debug ? context.getParameter(debug.UNMASKED_RENDERER_WEBGL) : "unknown",
    revision: T.REVISION,
    captureMs: [],
    peakHeap: 0,
  };
  const sample = () => {
    stats.peakHeap = Math.max(stats.peakHeap, performance.memory?.usedJSHeapSize ?? 0);
  };
  const renderer = new T.WebGLRenderer({ canvas, context });
  const scene = new T.Scene();
  scene.background = new T.Color("#e7e8ea");
  const light = new T.DirectionalLight(0xffffff, 2.1);
  light.position.set(1, 4, 2);
  scene.add(light, new T.HemisphereLight(0xffffff, 0xc3cad8, 1.65));
  const actors = {};
  for (const [name, actor] of Object.entries(spec.cast)) {
    actors[name] = mannequin(actor.color);
    scene.add(actors[name]);
  }
  function place(c, sign = 1) {
    for (const [name, body] of Object.entries(actors)) {
      body.visible = !!c.actors[name];
      if (!body.visible) continue;
      const [x, z, degrees] = c.actors[name];
      body.position.set(sign * x, 0, z);
      body.rotation.y = (sign * degrees * Math.PI) / 180;
    }
    light.position.x = sign;
  }
  const shots = {},
    pixels = {};
  const sheet = document.createElement("canvas");
  sheet.width = 1152;
  sheet.height = 678;
  const collage = sheet.getContext("2d");
  collage.fillStyle = "#f8f4ed";
  collage.fillRect(0, 0, 1152, 678);
  [...Object.keys(spec.cast), "studio"].forEach((name, i) => {
    const asset = illustration(name);
    shots[name] = asset.toDataURL();
    if (i < 3) collage.drawImage(asset, 12 + i * 190, 8, 180, 225);
    else collage.drawImage(asset, 0, 81, 1024, 414, 583, 8, 557, 225);
  });
  place(spec.cases[2]);
  renderer.setSize(1280, 360, false);
  renderer.setScissorTest(true);
  const editor = camera({ position: [3, 5, 3], target: [0, 0.85, 0], fov: 45 }, 16 / 9);
  const preview = camera(spec.cases[2].camera, 16 / 9);
  const times = [];
  for (let frame = 0; frame < 70; frame++) {
    const time = await new Promise(requestAnimationFrame);
    if (frame >= 9) times.push(time);
    editor.position.x = 3 + Math.sin(frame / 25);
    editor.lookAt(0, 0.85, 0);
    for (const [x, cam] of [
      [0, editor],
      [640, preview],
    ]) {
      renderer.setViewport(x, 0, 640, 360);
      renderer.setScissor(x, 0, 640, 360);
      renderer.render(scene, cam);
    }
    sample();
  }
  stats.fps = 60000 / (times.at(-1) - times[0]);
  const snapshot = document.createElement("canvas");
  const ctx = snapshot.getContext("2d");
  snapshot.width = 640;
  snapshot.height = 360;
  for (const [x, key] of [
    [0, "leftViewport"],
    [640, "rightViewport"],
  ]) {
    ctx.drawImage(canvas, x, 0, 640, 360, 0, 0, 640, 360);
    pixels[key] = measure(snapshot).lin;
    if (!pixels[key].count) throw new Error("empty viewport");
  }
  renderer.setScissorTest(false);
  // Encode linear camera-space metres, not the non-linear GPU depth buffer.
  // The visible range excludes black so distant actors remain distinct from the background.
  const depthMaterial = new T.ShaderMaterial({
    uniforms: { bounds: { value: new T.Vector2() } },
    vertexShader: `
      varying float distanceZ;
      void main() {
        vec4 viewPosition = modelViewMatrix * vec4(position, 1.);
        distanceZ = -viewPosition.z;
        gl_Position = projectionMatrix * viewPosition;
      }`,
    fragmentShader: `
      uniform vec2 bounds;
      varying float distanceZ;
      void main() {
        float z = clamp((distanceZ - bounds.x) / (bounds.y - bounds.x), 0., 1.);
        gl_FragColor = vec4(vec3(mix(1., .24, z)), 1.);
      }`,
  });
  const depthCanvas = document.createElement("canvas");
  const depthContext = depthCanvas.getContext("2d", { willReadFrequently: true });
  // One visible actor per pixel. These channels identify actors, not their proxy colours.
  const labels = {
    lin: new T.MeshBasicMaterial({ color: 0xff0000 }),
    gu: new T.MeshBasicMaterial({ color: 0x00ff00 }),
    su: new T.MeshBasicMaterial({ color: 0x0000ff }),
  };
  function captureIds(cam, w, h) {
    const originals = new Map();
    try {
      for (const [id, actor] of Object.entries(actors)) {
        actor.traverseVisible((part) => {
          if (!part.isMesh) return;
          originals.set(part, part.material);
          part.material = labels[id];
        });
      }
      // Render together so the depth test resolves occlusion, even at the same screen position.
      renderer.render(scene, cam);
      depthContext.drawImage(canvas, 0, 0);
      const image = depthContext.getImageData(0, 0, w, h);
      const data = image.data;
      for (let i = 0; i < data.length; i += 4) {
        const max = Math.max(data[i], data[i + 1], data[i + 2]);
        if (max === 0) continue;
        // Resolve multisampled silhouettes to exactly one label, including ties.
        const winner = data[i] === max ? i : data[i + 1] === max ? i + 1 : i + 2;
        data[i] = data[i + 1] = data[i + 2] = 0;
        data[winner] = 255;
      }
      depthContext.putImageData(image, 0, 0);
      return depthCanvas.toDataURL("image/png");
    } finally {
      for (const [part, material] of originals) part.material = material;
    }
  }
  const grounding = {};
  function capture(c, name, sign = 1, portrait = false) {
    place(c, sign);
    const [w, h] = portrait ? [576, 1024] : [1024, 576];
    const cam = camera(c.camera, w / h);
    if (portrait) {
      cam.position.z = 6;
      cam.lookAt(...c.camera.target);
    }
    renderer.setSize(w, h, false);
    const start = performance.now();
    renderer.render(scene, cam);
    shots[name] = canvas.toDataURL("image/png");
    stats.captureMs.push(performance.now() - start);
    if (c.id === "depth") grounding[name] = projectedGround(cam, actors, w, h);
    snapshot.width = w;
    snapshot.height = h;
    ctx.drawImage(canvas, 0, 0);
    pixels[name] = measure(snapshot);
    if (!portrait && name !== "restored") {
      const distances = Object.values(actors)
        .filter((body) => body.visible)
        .map((body) => -cam.worldToLocal(body.position.clone().setY(1)).z);
      depthMaterial.uniforms.bounds.value.set(Math.min(...distances) - 0.45, Math.max(...distances) + 0.45);
      const background = scene.background;
      try {
        scene.background = new T.Color(0);
        scene.overrideMaterial = depthMaterial;
        renderer.render(scene, cam);
        shots[name + "-z"] = canvas.toDataURL("image/png");
        depthCanvas.width = w;
        depthCanvas.height = h;
        depthContext.drawImage(canvas, 0, 0);
        pixels[name + "-z"] = measure(snapshot, depthContext.getImageData(0, 0, w, h).data);
        scene.overrideMaterial = null;
        shots[name + "-ids"] = captureIds(cam, w, h);
      } finally {
        scene.background = background;
        scene.overrideMaterial = null;
      }
    }
    sample();
  }
  for (const [i, c] of spec.cases.entries()) {
    capture(c, c.id);
    collage.drawImage(snapshot, 12 + i * 380, 245, 368, 207);
    capture(c, c.id + "-reverse", -1);
    collage.drawImage(snapshot, 12 + i * 380, 461, 368, 207);
  }
  const depthShot = spec.cases.find((c) => c.id === "depth");
  const calibrated = {
    ...depthShot,
    camera: groundedCamera(depthShot, { fov: 22, horizonY: 196, farFootY: 454, height: 576 }),
  };
  capture(calibrated, "depth-grounded");
  capture(calibrated, "depth-grounded-reverse", -1);
  // The mannequin faces +Z at zero yaw. Aim the entire root at Lin, not just the nose.
  const [x, z] = calibrated.actors.gu;
  const [targetX, targetZ] = calibrated.actors.lin;
  const yaw = T.MathUtils.radToDeg(Math.atan2(targetX - x, targetZ - z));
  const turned = { ...calibrated, actors: { ...calibrated.actors, gu: [x, z, yaw] } };
  for (const sign of [1, -1]) {
    const name = sign === 1 ? "depth-body" : "depth-body-reverse";
    capture(turned, name, sign);
    grounding[name].yaw = T.MathUtils.radToDeg(actors.gu.rotation.y);
  }
  capture(spec.cases[0], "portrait", 1, true);
  capture(spec.cases[0], "restored");
  shots.overview = sheet.toDataURL();
  depthMaterial.dispose();
  for (const material of Object.values(labels)) material.dispose();
  scene.traverse((obj) => {
    obj.geometry?.dispose();
    obj.material?.dispose();
  });
  renderer.dispose();
  return { status: "ok", shots, stats, pixels, grounding };
}
