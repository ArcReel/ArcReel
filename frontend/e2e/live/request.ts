import { expect, type APIRequestContext } from "@playwright/test";

export async function postOk(request: APIRequestContext, url: string, data?: unknown) {
  const res = await request.post(url, { data });
  expect(res.ok(), await res.text()).toBe(true);
  return res;
}

export async function post<T = unknown>(request: APIRequestContext, path: string, data?: unknown): Promise<T> {
  const response = await postOk(request, path, data);
  return (await response.json()) as T;
}
