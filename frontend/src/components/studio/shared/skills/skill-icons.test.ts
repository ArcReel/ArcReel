import { expect, it } from "vitest";
import { readFrontmatterIcon, resolveSkillIcon, writeFrontmatterIcon } from "./skill-icons";

it("edits metadata without touching comments, examples, line endings or the body", () => {
  const text = "\uFEFF---\r\nname: demo\r\ndescription: |\r\n  icon: code\r\nmetadata:\r\n  icon: ' MIC ' # keep\r\n---\r\nicon: scissors";
  expect(readFrontmatterIcon(text)).toBe("mic");
  const changed = writeFrontmatterIcon(text, "camera");
  expect(changed).toBe(text.replace("' MIC '", "camera"));
  const cleared = writeFrontmatterIcon(changed, null);
  expect(readFrontmatterIcon(cleared)).toBeNull();
  expect(cleared).toContain("# keep\r\n---\r\nicon: scissors");
});

it("does not rewrite unfinished YAML or infer an icon from a description", () => {
  const broken = "---\nname: [\n---\nexample";
  expect(writeFrontmatterIcon(broken, "film")).toBe(broken);
  const text = "---\ndescription: |\n  icon: film\n---\n";
  expect(readFrontmatterIcon(text)).toBeNull();
  expect(writeFrontmatterIcon(writeFrontmatterIcon(text, "music"), null)).toBe(text);
});

it("uses the same fallback for missing and unknown icons", () => {
  expect(resolveSkillIcon("story", "unknown")).toEqual(resolveSkillIcon("story"));
  expect(resolveSkillIcon("story", "camera").name).toBe("camera");
});
