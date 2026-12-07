import { describe, expect, it } from "vitest";

type Messages = Record<string, unknown>;

const zh = import.meta.glob<Messages>("./zh/*.ts", { eager: true, import: "default" });
const vi = import.meta.glob<Messages>("./vi/*.ts", { eager: true, import: "default" });
const en = import.meta.glob<Messages>("./en/*.ts", { eager: true, import: "default" });
const ru = import.meta.glob<Messages>("./ru/*.ts", { eager: true, import: "default" });

function entries(modules: Record<string, Messages>): [string, string][] {
  const out: [string, string][] = [];
  const walk = (prefix: string, value: unknown) => {
    if (typeof value === "string") out.push([prefix, value]);
    else if (value && typeof value === "object") {
      for (const [k, v] of Object.entries(value)) walk(`${prefix}.${k}`, v);
    }
  };
  for (const [path, messages] of Object.entries(modules)) walk(path, messages);
  return out;
}

describe("locale wording", () => {
  it.each([
    ["zh", zh, /Agent\s*(供应商|凭证)/i],
    ["en", en, /\bagent (providers?|credentials?)\b/i],
    ["vi", vi, /nhà cung cấp Agent|thông tin xác thực Agent/iu],
    ["ru", ru, /(?:провайдер|поставщик)\p{L}* (?:для )?(?:агента|Agent)|уч[её]тные данные агента/iu],
  ] as const)("uses current agent connection terminology in %s", (_, modules, obsoleteTerm) => {
    const offenders = entries(modules).filter(([, text]) => obsoleteTerm.test(text) || /Claude (?:Agent )?SDK/i.test(text));
    expect(offenders.map(([key]) => key)).toEqual([]);
  });

  it.each([
    ["zh", zh, "全局资产库", "风格参考图始终保存在本地", "数据库仍保存在本地"],
    ["en", en, "global asset library", "style reference images always stay local", "database stay local"],
    ["vi", vi, "thư viện tài sản chung", "ảnh tham chiếu phong cách luôn lưu cục bộ", "cơ sở dữ liệu vẫn được lưu cục bộ"],
    ["ru", ru, "общей библиотеке ресурсов", "изображения стиля всегда остаются локальными", "база данных остаются локальными"],
  ] as const)("describes image storage without the obsolete local-only exception in %s", (locale, modules, library, obsolete, localData) => {
    const description = modules[`./${locale}/dashboard.ts`].new_image_target_desc;
    expect(description).toContain(library);
    expect(description).not.toContain(obsolete);
    expect(description).toContain(localData);
  });

  it.each([
    ["zh", zh, /发送至所选服务/, /平面/],
    ["en", en, /send existing context to the selected service/, /plane/i],
    ["ru", ru, /контекст будет отправлен выбранному сервису/, /контур/i],
    ["vi", vi, /ngữ cảnh hiện có sẽ được gửi đến dịch vụ đã chọn/, /mặt phẳng/i],
  ] as const)("explains cross-service context sharing and billing in %s", (locale, modules, disclosure, internalTerm) => {
    const labels = modules[`./${locale}/dashboard.ts`];
    expect(labels.agent_switch_connection_cache_warning).toMatch(disclosure);
    for (const key of ["agent_billing_mode_label", "agent_billing_mode_hint", "usage_subscription_plane_title", "usage_subscription_badge"]) {
      expect(labels[key]).not.toMatch(internalTerm);
    }
  });

  it("uses a full-width colon after Chinese text in the zh pack", () => {
    const offenders = entries(zh).filter(([, text]) => /\p{Script=Han}\s?:/u.test(text));
    expect(offenders).toEqual([]);
  });

  it("uses「…」for ellipses and「」for quotes in the zh pack", () => {
    const offenders = entries(zh).filter(([, text]) => /\.\.\.|……|"[^"]*"/.test(text));
    expect(offenders).toEqual([]);
  });

  it("writes value ranges with「～」in the zh pack", () => {
    const range =
      /\{\{\w+\}\}\s?[-–]\s?(\d|\{\{)|\d\s?[-–]\s?\{\{|\d%\s?[-–]\s?\d|\d\s?[-–]\s?\d+(\.\d+)?(%|\s?[\p{Script=Han}A-Za-z])/u;
    const offenders = entries(zh).filter(([, text]) => range.test(text));
    expect(offenders).toEqual([]);
  });

  it.each([
    ["en", en],
    ["vi", vi],
    ["ru", ru],
  ])("keeps Chinese text and full-width punctuation out of the %s pack", (_, modules) => {
    const offenders = entries(modules).filter(([, text]) => /[\p{Script=Han}\u3000-\u303f\uff01-\uff5e]/u.test(text));
    expect(offenders).toEqual([]);
  });

  it("calls a derivative「phái sinh」throughout the vi pack, never「biến thể」", () => {
    const offenders = entries(vi).filter(([, text]) => /biến thể/iu.test(text));
    expect(offenders).toEqual([]);
  });
});
