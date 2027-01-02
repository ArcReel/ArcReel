import { isAlias, isMap, isScalar, isSeq, parseDocument } from "yaml";

const iconPattern = /^[a-z0-9][a-z0-9-]{0,31}$/;

function hasReferences(node: unknown): boolean {
  if (isAlias(node)) return true;
  if (isScalar(node)) return !!node.anchor;
  if (isSeq(node)) return !!node.anchor || node.items.some(hasReferences);
  return isMap(node) && (!!node.anchor || node.has("<<") ||
    node.items.some(({ key, value }) => hasReferences(key) || hasReferences(value)));
}

function frontmatter(markdown: string) {
  const match = /^(\uFEFF?---(\r?\n))([\s\S]*?\n)---(?=\r?\n|$)/.exec(markdown);
  if (!match) return null;
  const [, start, newline, source] = match;
  const doc = parseDocument(source);
  const root = doc.contents;
  if (doc.errors.length || !isMap(root) || hasReferences(root)) return null;
  const metadata = root.get("metadata", true);
  const map = isMap(metadata) && metadata.has("icon") ? metadata : root;
  const value = map.get("icon");
  const name = typeof value === "string" ? value.trim().toLowerCase() : "";
  return { start, newline, source, doc, root, map, icon: iconPattern.test(name) ? name : null };
}

export function readFrontmatterIcon(markdown: string): string | null {
  return frontmatter(markdown)?.icon ?? null;
}

export function writeFrontmatterIcon(markdown: string, icon: string | null): string {
  const header = frontmatter(markdown);
  if (!header || (icon !== null && !iconPattern.test(icon))) return markdown;
  const { start, newline, source, doc, root, map } = header;
  if (!icon && !map.has("icon")) return markdown;
  const node = map.get("icon", true);
  const body = markdown.slice(start.length + source.length);

  let patch: string | undefined;
  if (!node && icon && !root.flow && !/^\.\.\.[ \t]*$/m.test(source)) {
    const offset = root.range[0];
    const indent = source.slice(source.lastIndexOf("\n", offset - 1) + 1, offset);
    if (/^[ \t]*$/.test(indent)) patch = source + indent + "icon: " + icon + newline;
  } else if (isScalar(node) && node.range && node.range[1] > node.range[0] &&
      !source.slice(node.range[0], node.range[1]).includes("\n")) {
    const [from, to] = node.range;
    if (icon) patch = source.slice(0, from) + icon + source.slice(to);
    else if (!map.flow && !(map !== root && root.has("icon"))) {
      const line = source.lastIndexOf("\n", from - 1) + 1;
      const tail = source.slice(to);
      if (/^[ \t]*icon:[ \t]*$/.test(source.slice(line, from))) {
        patch = source.slice(0, line) + (/^[ \t]*#/.test(tail) ? tail : tail.replace(/^[ \t]*\r?\n/, ""));
      }
    }
  }
  if (patch !== undefined) {
    const candidate = start + patch + body;
    if (readFrontmatterIcon(candidate) === icon) return candidate;
  }

  if (icon) doc.setIn(map === root ? ["icon"] : ["metadata", "icon"], icon);
  else {
    if (map !== root) map.delete("icon");
    doc.delete("icon");
  }
  return start + doc.toString({ lineWidth: 0 }).replace(/\n/g, newline) + body;
}
