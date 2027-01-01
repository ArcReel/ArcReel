import { describe, expect, it } from "vitest";
import {
  definitionFileName,
  isRenderableDefinition,
  newEndpointDefinition,
  readPaths,
  renameKey,
  sectionOfIssuePath,
  writePaths,
} from "./endpoint-definition-draft";

describe("readPaths / writePaths", () => {
  it("reads both the shorthand array and the full object form", () => {
    expect(readPaths(["$.a", "$.b"])).toEqual(["$.a", "$.b"]);
    expect(readPaths({ paths: ["$.a"], accept: "scalar" })).toEqual(["$.a"]);
    expect(readPaths(undefined)).toEqual([]);
  });

  it("keeps the original path spec shape and accept setting when writing", () => {
    expect(writePaths({ paths: ["$.a"], accept: "scalar" }, ["$.b"])).toEqual({
      paths: ["$.b"],
      accept: "scalar",
    });
    expect(writePaths(["$.a"], ["$.b"])).toEqual(["$.b"]);
    expect(writePaths(undefined, ["$.b"])).toEqual(["$.b"]);
    expect(writePaths(["$.a"], [])).toEqual([]);
  });

  it("carries json_decode path items through a round trip untouched", () => {
    const spec = [{ path: "$.payload", json_decode: true, then: ["$.url"] }];
    const expected = structuredClone(spec);
    expect(writePaths(spec, readPaths(spec))).toEqual(expected);
  });
});

describe("sectionOfIssuePath", () => {
  it("maps a diagnostic path onto the form section that owns it", () => {
    expect(sectionOfIssuePath("poll.extract.video_url[0]")).toBe("poll");
    expect(sectionOfIssuePath("result.extract.video_url")).toBe("poll");
    expect(sectionOfIssuePath("submit.body.model")).toBe("submit");
    expect(sectionOfIssuePath("auth.headers.Authorization")).toBe("auth");
    expect(sectionOfIssuePath("status_map.pending")).toBe("status");
    expect(sectionOfIssuePath("capabilities.first_frame")).toBe("capabilities");
    expect(sectionOfIssuePath("inputs.first_frame.source")).toBe("inputs");
  });

  it("claims no section for fields the form has no controls for", () => {
    expect(sectionOfIssuePath("$")).toBeNull();
    expect(sectionOfIssuePath("enum_maps.resolution")).toBeNull();
    expect(sectionOfIssuePath("defaults.resolution")).toBeNull();
    expect(sectionOfIssuePath("schema_version")).toBeNull();
  });
});

describe("renameKey", () => {
  it("renames in place instead of moving the entry to the end", () => {
    const renamed = renameKey({ a: 1, b: 2, c: 3 }, "b", "z", 2);
    expect(Object.keys(renamed)).toEqual(["a", "z", "c"]);
    expect(renamed.z).toBe(2);
  });

  it.each(["constructor", "toString", "__proto__"])("allows the unused own key %s", (key) => {
    expect(renameKey({ "": "value" }, "", key, "value")).toEqual({ [key]: "value" });
  });
});

describe("newEndpointDefinition", () => {
  it("prefills a renderable draft with a method, status mapping, and empty extraction paths", () => {
    const definition = newEndpointDefinition("Ada");
    expect(definition.meta.author).toBe("Ada");
    expect(definition.submit.method).toBe("POST");
    expect(definition.status_map).toEqual({
      queued: "queued",
      processing: "running",
      succeeded: "succeeded",
      failed: "failed",
    });
    expect(isRenderableDefinition(definition)).toBe(true);
    expect(definition.capabilities).toBeUndefined();
    expect(readPaths(definition.submit.extract.task_id)).toEqual([]);
    expect(readPaths(definition.poll.extract.status)).toEqual([]);
  });
});

describe("isRenderableDefinition", () => {
  it("rejects syntactically valid JSON that misses a dereferenced container", () => {
    expect(isRenderableDefinition({})).toBe(false);
    expect(isRenderableDefinition(null)).toBe(false);
    expect(isRenderableDefinition([])).toBe(false);
    const noSubmitExtract = newEndpointDefinition("Ada") as unknown as Record<string, unknown>;
    noSubmitExtract.submit = { method: "POST", url: "" };
    expect(isRenderableDefinition(noSubmitExtract)).toBe(false);
    const noPollExtract = newEndpointDefinition("Ada") as unknown as Record<string, unknown>;
    noPollExtract.poll = { method: "GET", url: "" };
    expect(isRenderableDefinition(noPollExtract)).toBe(false);
    const noMeta = newEndpointDefinition("Ada") as unknown as Record<string, unknown>;
    delete noMeta.meta;
    expect(isRenderableDefinition(noMeta)).toBe(false);
  });

  it.each([
    { media_type: "audio" },
    { inputs: { x: null } },
    { meta: { author: {} } },
    { poll: { extract: { video_url: { paths: "url" } } } },
    { submit: { extract: { task_id: [null] } } },
    { result: { url: "/" } },
  ])("rejects nested fields that would break the editor: %j", (fields) => {
    expect(isRenderableDefinition({ ...newEndpointDefinition("Ada"), ...fields })).toBe(false);
  });

  it("tolerates missing leaf fields inside the containers", () => {
    const sparse = {
      meta: {},
      submit: { extract: {} },
      poll: { extract: {} },
    };
    expect(isRenderableDefinition(sparse)).toBe(true);
  });
});

describe("definitionFileName", () => {
  function named(name: string) {
    const definition = newEndpointDefinition("Ada");
    definition.meta.name = name;
    return definition;
  }

  it("derives a lowercase hyphenated slug from the endpoint name", () => {
    expect(definitionFileName(named("Example Video API"))).toBe("example-video-api.json");
    expect(definitionFileName(named("  Kling_2.1 -- Pro! "))).toBe("kling-2-1-pro.json");
  });

  it("strips accents and drops other non-ASCII characters", () => {
    expect(definitionFileName(named("Résumé Vidéo"))).toBe("resume-video.json");
    expect(definitionFileName(named("Tạo video nhanh"))).toBe("tao-video-nhanh.json");
    expect(definitionFileName(named("可灵 Kling 视频"))).toBe("kling.json");
  });

  it("falls back to a generic name when nothing ASCII remains", () => {
    expect(definitionFileName(named("可灵视频"))).toBe("endpoint.json");
    expect(definitionFileName(newEndpointDefinition("Ada"))).toBe("endpoint.json");
  });

  it("caps the slug at 64 characters without a trailing hyphen", () => {
    const fileName = definitionFileName(named(`${"a".repeat(63)} b`));
    expect(fileName).toBe(`${"a".repeat(63)}.json`);
  });

  it("uses the market installation slug when the endpoint has one", () => {
    expect(definitionFileName(named("Demo (tuned)"), "kling-master")).toBe("kling-master.json");
  });
});
