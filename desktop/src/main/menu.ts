import { Menu, type MenuItemConstructorOptions } from "electron";
import type { SavedConnection } from "../shared/desktop-bridge";

export function installMenu(
  zh: boolean,
  active: SavedConnection | undefined,
  connections: SavedConnection[],
  select: (connection?: SavedConnection) => void,
) {
  const mac = process.platform === "darwin";
  const item = (connection?: SavedConnection): MenuItemConstructorOptions => ({
    label: connection?.label ?? (zh ? "本机工作区" : "Local Workspace"),
    type: "radio",
    checked: active?.id === connection?.id,
    click: () => select(connection),
  });
  Menu.setApplicationMenu(
    Menu.buildFromTemplate([
      { role: mac ? "appMenu" : "fileMenu" },
      { role: "editMenu" },
      { role: "viewMenu" },
      {
        label: zh ? "工作区" : "Workspace",
        submenu: [item(), ...connections.map(item)],
      },
      { role: "windowMenu" },
    ]),
  );
}
