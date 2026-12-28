import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { Router, useLocation } from "wouter";
import { memoryLocation } from "wouter/memory-location";
import { SecondaryRail } from "./SecondaryRail";

vi.mock("@/hooks/useIsMobile", () => ({ useIsMobile: () => true }));

function Picker() {
  const [path] = useLocation();
  return (
    <SecondaryRail label="端点" activeId={path} replace groups={[
      { id: "mine", label: "我的", items: [{ id: "/custom", href: "/custom", label: "自定义视频", icon: null }] },
      { id: "builtin", label: "内置", items: [{ id: "/video", href: "/video", label: "视频", description: "使用中", icon: null }] },
    ]} />
  );
}

it("移动端选择器打开当前分组，切换分组并选择端点后导航并关闭面板", async () => {
  const user = userEvent.setup();
  const router = memoryLocation({ path: "/video", record: true });
  render(<Router hook={router.hook}><Picker /></Router>);
  const trigger = screen.getByRole("button", { name: /视频.*使用中/ });
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  await user.click(trigger);
  const sheet = within(await screen.findByRole("dialog", { name: "端点" }));
  expect(trigger).toHaveAttribute("aria-expanded", "true");
  expect(sheet.getByRole("link", { name: /视频/ })).toHaveAttribute("aria-current", "page");
  await user.click(sheet.getByRole("tab", { name: /我的/ }));
  await user.click(await sheet.findByRole("link", { name: "自定义视频" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(router.history).toEqual(["/custom"]);
  expect(screen.getByRole("button", { name: /自定义视频/ })).toHaveAttribute("aria-expanded", "false");
});
