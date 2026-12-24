import { Menu, type MenuItemConstructorOptions } from "electron";
import type { SavedConnection } from "../shared/desktop-bridge";

export function installMenu(
  zh: boolean,
  active: SavedConnection | undefined,
  connections: SavedConnection[],
  select: (connection?: SavedConnection) => void,
  manage: () => void,
) {
  const mac = process.platform === "darwin";
  const item = (connection?: SavedConnection): MenuItemConstructorOptions => ({
    label: connection?.label ?? (zh ? "本机工作区" : "Local Workspace"),
    type: "radio",
    checked: active?.id === connection?.id,
    accelerator: active && !connection ? "CommandOrControl+Shift+L" : undefined,
    click: () => select(connection),
  });
  const workspace = [item(), ...connections.map(item)];
  if (active)
    workspace.push(
      { type: "separator" },
      {
        label: zh ? "在本机管理连接…" : "Manage Connections Locally…",
        click: manage,
      },
    );
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      { role: mac ? "appMenu" : "fileMenu" },
      { role: "editMenu" },
      { role: "viewMenu" },
      {
        label: zh ? "工作区" : "Workspace",
        submenu: workspace,
      },
      { role: "windowMenu" },
    ]),
  );
  return () => Menu.buildFromTemplate(workspace);
}
