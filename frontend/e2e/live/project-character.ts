import { expect, type APIRequestContext } from "@playwright/test";

export async function expectProjectCharacter(
  request: APIRequestContext,
  projectName: string,
  title: string,
  character: string,
  description: string,
  sheet: Buffer,
) {
  const projectId = encodeURIComponent(projectName);
  const response = await request.get(`/api/v1/projects/${projectId}`);
  await expect(response).toBeOK();
  const { project } = await response.json() as {
    project: {
      title: string;
      characters: Record<string, { description: string; character_sheet: string }>;
      episodes: Array<{ episode: number; title: string }>;
    };
  };
  expect(project.title).toBe(title);
  const item = project.characters[character];
  expect(item).toMatchObject({ description, character_sheet: expect.stringMatching(/^characters\//) });
  const path = item.character_sheet.split("/").map(encodeURIComponent).join("/");
  const file = await request.get(`/api/v1/files/${projectId}/${path}`);
  await expect(file).toBeOK();
  expect(await file.body()).toEqual(sheet);
  return project;
}
