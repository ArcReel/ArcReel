import { authTest as test, expect } from "./auth-fixture.ts";

test.use({ extraHTTPHeaders: { "Accept-Language": "zh" } });

test("independent AUTH_ENABLED=true server enforces 401/login gate, real login, authenticated API/MCP, expired JWT, and cleared-session re-gating", async ({
  page,
  request,
  baseURL,
  authServer,
}) => {
  // Confirm true instance isolation from the default AUTH_ENABLED=false live backend.
  expect(authServer.baseURL).not.toBe(baseURL);
  const statusResp = await request.get(`${authServer.baseURL}/api/v1/auth/status`);
  await expect(statusResp).toBeOK();
  expect(await statusResp.json()).toEqual({ enabled: true });

  // 1. Unauthenticated API & MCP requests must be rejected with 401.
  expect((await request.get(`${authServer.baseURL}/api/v1/projects`)).status()).toBe(401);
  expect((await request.get(`${authServer.baseURL}/api/v1/auth/verify`)).status()).toBe(401);
  expect(
    (
      await request.post(`${authServer.baseURL}/mcp`, {
        headers: { Accept: "application/json, text/event-stream", "Content-Type": "application/json" },
        data: { jsonrpc: "2.0", id: 1, method: "initialize", params: {} },
      })
    ).status(),
  ).toBe(401);

  // 2. Unauthenticated browser navigation redirects to /login?from=...
  await page.goto(`${authServer.baseURL}/app/settings?section=general`);
  await expect(page).toHaveURL(/\/login\?from=%2Fapp%2Fsettings%3Fsection%3Dgeneral/);
  await expect(page.getByTestId("login-page")).toBeVisible();

  // 3. Wrong password fails with real 401 alert and stays on /login.
  await page.getByLabel("用户名").fill(authServer.username);
  await page.getByLabel("密码").fill("wrong-password-123");
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page.getByRole("alert")).toBeVisible();
  await expect(page).toHaveURL(/\/login/);

  // 4. Real login issues a valid JWT, redirects back to ?from, and survives reload.
  await page.getByLabel("密码").fill(authServer.password);
  const tokenReplyPromise = page.waitForResponse(
    (resp) => resp.request().method() === "POST" && new URL(resp.url()).pathname === "/api/v1/auth/token",
  );
  await page.getByRole("button", { name: "登录" }).click();
  const tokenReply = await tokenReplyPromise;
  expect(tokenReply.status()).toBe(200);
  const { access_token: token } = (await tokenReply.json()) as { access_token: string };
  expect(token.length).toBeGreaterThan(20);

  await expect(page).toHaveURL(`${authServer.baseURL}/app/settings?section=general`);
  // Dismiss first-run onboarding using the real JWT so reload remains on the requested settings page.
  await expect(
    await request.post(`${authServer.baseURL}/api/v1/onboarding/seen`, {
      headers: { Authorization: `Bearer ${token}` },
      data: {},
    }),
  ).toBeOK();
  await page.goto(`${authServer.baseURL}/app/settings?section=general`);
  await expect(page.getByRole("combobox", { name: "界面语言" })).toBeVisible();
  await page.reload();
  await expect(page).toHaveURL(`${authServer.baseURL}/app/settings?section=general`);
  await expect(page.getByRole("combobox", { name: "界面语言" })).toBeVisible();

  // 5. Authenticated API calls work with real JWT; creating & revoking an API key enforces access.
  const verifyResp = await request.get(`${authServer.baseURL}/api/v1/auth/verify`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  await expect(verifyResp).toBeOK();
  expect(await verifyResp.json()).toEqual({ valid: true, username: authServer.username });

  const createdBeforeMs = Date.now();
  const createKeyResp = await request.post(`${authServer.baseURL}/api/v1/api-keys`, {
    headers: { Authorization: `Bearer ${token}` },
    data: { name: "Auth Live Key", expires_days: 7 },
  });
  await expect(createKeyResp).toBeOK();
  const createdKey = (await createKeyResp.json()) as { id: number; key: string; expires_at: string | null };
  expect(createdKey.key.startsWith("arc-")).toBe(true);
  expect(createdKey.expires_at).toBeTruthy();
  const expiresMs = Date.parse(createdKey.expires_at ?? "");
  const deltaDays = (expiresMs - createdBeforeMs) / (24 * 60 * 60 * 1000);
  expect(deltaDays).toBeGreaterThan(6.5);
  expect(deltaDays).toBeLessThan(7.5);

  const keyAuthResp = await request.get(`${authServer.baseURL}/api/v1/projects`, {
    headers: { Authorization: `Bearer ${createdKey.key}` },
  });
  await expect(keyAuthResp).toBeOK();

  const mcpInitBody = {
    jsonrpc: "2.0",
    id: 2,
    method: "initialize",
    params: {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "auth-live-e2e", version: "1.0.0" },
    },
  };
  const mcpAuthedResp = await request.post(`${authServer.baseURL}/mcp`, {
    headers: {
      Authorization: `Bearer ${createdKey.key}`,
      Accept: "application/json, text/event-stream",
      "Content-Type": "application/json",
    },
    data: mcpInitBody,
  });
  await expect(mcpAuthedResp).toBeOK();
  expect(await mcpAuthedResp.text()).toContain("serverInfo");

  const revokeResp = await request.delete(`${authServer.baseURL}/api/v1/api-keys/${createdKey.id}`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  await expect(revokeResp).toBeOK();
  expect(
    (
      await request.get(`${authServer.baseURL}/api/v1/projects`, {
        headers: { Authorization: `Bearer ${createdKey.key}` },
      })
    ).status(),
  ).toBe(401);
  expect(
    (
      await request.post(`${authServer.baseURL}/mcp`, {
        headers: {
          Authorization: `Bearer ${createdKey.key}`,
          Accept: "application/json, text/event-stream",
          "Content-Type": "application/json",
        },
        data: mcpInitBody,
      })
    ).status(),
  ).toBe(401);

  // 6. Expired JWT is rejected by the backend (401) and forces the SPA back to /login.
  const expiredToken = authServer.signExpiredToken(authServer.username);
  expect(
    (
      await request.get(`${authServer.baseURL}/api/v1/auth/verify`, {
        headers: { Authorization: `Bearer ${expiredToken}` },
      })
    ).status(),
  ).toBe(401);

  await page.evaluate((jwt) => localStorage.setItem("arcreel_auth_token", jwt), expiredToken);
  await page.goto(`${authServer.baseURL}/app/projects`);
  await expect(page).toHaveURL(/\/login\?from=%2Fapp%2Fprojects/);
  expect(await page.evaluate(() => localStorage.getItem("arcreel_auth_token"))).toBeNull();

  // 7. Re-login followed by missing-session token removal gates protected routes again.
  await page.getByLabel("用户名").fill(authServer.username);
  await page.getByLabel("密码").fill(authServer.password);
  await page.getByRole("button", { name: "登录" }).click();
  await expect(page).toHaveURL(`${authServer.baseURL}/app/projects`);

  await page.evaluate(() => localStorage.removeItem("arcreel_auth_token"));
  await page.goto(`${authServer.baseURL}/app/projects`);
  await expect(page).toHaveURL(/\/login\?from=%2Fapp%2Fprojects/);
});
