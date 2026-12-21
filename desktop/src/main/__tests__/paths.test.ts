import { it, expect } from "vitest";
import { defaultDataDir, isOneDrivePath } from "../paths";
it("keeps local data outside Roaming and Documents", () => {
  expect(defaultDataDir("darwin", "/home/me", {})).toBe(
    "/home/me/Library/Application Support/ArcReel/data",
  );
  expect(
    defaultDataDir("win32", "C:/me", {
      APPDATA: "Roaming",
      LOCALAPPDATA: "D:/Local",
    }),
  ).toBe("D:\\Local\\ArcReel\\data");
  expect(defaultDataDir("win32", "C:/me", {})).toBe(
    "C:\\me\\AppData\\Local\\ArcReel\\data",
  );
});
it("matches path boundaries and configured OneDrive roots", () => {
  const env = { OneDriveCommercial: "C:/company" };
  expect(isOneDrivePath("C:/me/OneDrive - Team/中文")).toBe(true);
  expect(isOneDrivePath("C:/me/OneDrive/cache")).toBe(true);
  expect(isOneDrivePath("c:/COMPANY/work", env)).toBe(true);
  expect(isOneDrivePath("c:/Company2/OneDriveBackup", env)).toBe(false);
});
