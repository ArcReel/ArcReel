import { Menu } from "electron";
import { expect, it, vi } from "vitest";
import { installMenu } from "../menu";

vi.mock("electron", () => ({
  Menu: {
    buildFromTemplate: (items: Electron.MenuItemConstructorOptions[]) => ({
      items,
    }),
    setApplicationMenu: vi.fn(),
  },
}));

it("offers the same escape shortcut, saved targets and management in the app and remote popup", () => {
  const connections = [
    { id: "a", label: "Studio A", baseUrl: "https://a" },
    { id: "b", label: "Studio B", baseUrl: "https://b" },
  ];
  const select = vi.fn();
  const manage = vi.fn();
  const popup = installMenu(false, connections[0], connections, select, manage);
  const installed = vi.mocked(Menu.setApplicationMenu).mock.lastCall![0]!;
  const items = popup().items;
  expect(installed.items.find((i) => i.label === "Workspace")?.submenu).toEqual(
    items,
  );
  expect(items[0]).toMatchObject({
    label: "Local Workspace",
    accelerator: "CommandOrControl+Shift+L",
  });
  expect(items[1].checked).toBe(true);
  items[0].click();
  expect(select).toHaveBeenCalledWith(undefined);
  items[2].click();
  expect(select).toHaveBeenLastCalledWith(connections[1]);
  items.at(-1)!.click();
  expect(manage).toHaveBeenCalledOnce();
  const local = installMenu(true, undefined, connections, select, manage)();
  expect(local.items[0].accelerator).toBeUndefined();
  expect(local.items[0].checked).toBe(true);
});
