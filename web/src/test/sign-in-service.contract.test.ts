/**
 * What mixd's server takes from the sign-in service, held against the real Better
 * Auth. Neon Auth runs Better Auth, on a version of its own choice.
 *
 * `infrastructure/services/sign_in_service.py` lets an account have an address
 * when the service answers "right code, no account". An update that changes one of
 * these answers fails here. Then change both files, before Neon has the update.
 */
import { betterAuth } from "better-auth";
import { memoryAdapter } from "better-auth/adapters/memory";
import { emailOTP } from "better-auth/plugins";
import { beforeEach, describe, expect, it, vi } from "vitest";

import refusals from "./sign-in-answers.json";

const BASE = "https://auth.test/neondb/auth";
const APP = "https://mixd.test";
const ADA = "ada@old.test";
const NEW = "ada@new.test";
const PASSWORD = "a-password-1";

function makeService({ needsConfirmed = false } = {}) {
  const db: Record<string, Record<string, unknown>[]> = {
    user: [],
    session: [],
    account: [],
    verification: [],
  };
  const codes = new Map<string, string>();
  const auth = betterAuth({
    baseURL: BASE,
    basePath: "/neondb/auth",
    secret: "a-secret-of-this-test-and-no-other-0123456789",
    trustedOrigins: [APP],
    database: memoryAdapter(db),
    telemetry: { enabled: false },
    // Better Auth looks at the origin only outside of tests, unless told to.
    advanced: { disableCSRFCheck: false, disableOriginCheck: false },
    emailAndPassword: {
      enabled: true,
      requireEmailVerification: needsConfirmed,
    },
    plugins: [
      emailOTP({
        sendVerificationOTP: async ({ email, otp, type }) => {
          codes.set(`${type} ${email}`, otp);
        },
      }),
    ],
  });

  async function post(path: string, body: object, cookie?: string) {
    const headers = new Headers({
      "content-type": "application/json",
      origin: APP,
    });
    if (cookie) headers.set("cookie", cookie);
    const response = await auth.handler(
      new Request(BASE + path, {
        method: "POST",
        headers,
        body: JSON.stringify(body),
      }),
    );
    return { response, body: await response.json() };
  }

  /** Status and code of an answer, as `sign-in-answers.json` has them. */
  async function refusal(path: string, body: object) {
    const answer = await post(path, body);
    return [answer.response.status, answer.body?.code];
  }

  const send = async (type: string, email: string) => {
    await post("/email-otp/send-verification-otp", { type, email });
    const code = codes.get(`${type} ${email}`);
    if (!code) throw new Error(`no code went to ${email}`);
    return code;
  };
  const check = "/email-otp/check-verification-otp";
  return { db, post, refusal, send, check };
}

describe("The sign-in service", () => {
  let service: ReturnType<typeof makeService>;
  const signUp = () =>
    service.post("/sign-up/email", {
      name: "Ada",
      email: ADA,
      password: PASSWORD,
    });

  beforeEach(async () => {
    vi.useRealTimers();
    service = makeService();
    await signUp();
    service.db.session.length = 0;
  });

  it("proves an address without an account by one refusal, and makes none", async () => {
    const otp = await service.send("sign-in", NEW);
    const asked = { email: NEW, type: "sign-in" };

    expect(
      await service.refusal(service.check, { ...asked, otp: "x" }),
    ).toEqual(refusals["wrong code"]);
    // The answer stays the same while the code is valid.
    for (const _ of [1, 2]) {
      expect(await service.refusal(service.check, { ...asked, otp })).toEqual(
        refusals["right code, no account"],
      );
    }
    expect(service.db.user).toHaveLength(1);
    expect(service.db.session).toHaveLength(0);
  });

  it("looks at the code before it looks for the account", async () => {
    expect(
      await service.refusal(service.check, {
        email: "nobody@mixd.invalid",
        type: "sign-in",
        otp: "000000",
      }),
    ).toEqual(refusals["code that nobody got"]);
  });

  it("stops at a code after three wrong tries, also for the right one", async () => {
    const otp = await service.send("sign-in", NEW);
    const asked = { email: NEW, type: "sign-in" };
    for (const _ of [1, 2, 3]) {
      await service.refusal(service.check, { ...asked, otp: "x" });
    }

    expect(await service.refusal(service.check, { ...asked, otp })).toEqual(
      refusals["code after too many tries"],
    );
  });

  it("ends a code after five minutes", async () => {
    const otp = await service.send("sign-in", NEW);
    vi.useFakeTimers({ now: Date.now() + 301_000, toFake: ["Date"] });

    expect(
      await service.refusal(service.check, {
        email: NEW,
        type: "sign-in",
        otp,
      }),
    ).toEqual(refusals["expired code"]);
  });

  it.each(["sign-in", "email-verification"])(
    "says yes to the right %s code of an account, and signs nobody in",
    async (type) => {
      const otp = await service.send(type, ADA);

      const { response, body } = await service.post(service.check, {
        email: ADA,
        type,
        otp,
      });

      expect([response.status, body]).toEqual([200, { success: true }]);
      expect(service.db.session).toHaveLength(0);
    },
  );

  it("checks a password with a sign-in, whose session a sign-out ends", async () => {
    const { response, body } = await service.post("/sign-in/email", {
      email: ADA,
      password: PASSWORD,
      rememberMe: false,
    });
    expect(response.status).toBe(200);
    expect(body.user.id).toBe(service.db.user[0].id);
    expect(service.db.session).toHaveLength(1);

    const cookie = response.headers
      .getSetCookie()
      .map((line) => line.split(";")[0])
      .join("; ");
    const end = await service.post("/sign-out", {}, cookie);

    expect(end.body.success).toBe(true);
    expect(service.db.session).toHaveLength(0);
  });

  it("says yes to a sign-out without the cookie, and ends nothing", async () => {
    await service.post("/sign-in/email", { email: ADA, password: PASSWORD });

    const { body } = await service.post("/sign-out", {});

    expect(body.success).toBe(true);
    expect(service.db.session).toHaveLength(1);
  });

  it.each([
    ["wrong password", "another-password"],
    ["password that is too long", "x".repeat(129)],
  ] as const)("refuses a %s", async (name, password) => {
    expect(
      await service.refusal("/sign-in/email", { email: ADA, password }),
    ).toEqual(refusals[name]);
  });

  it("says that an address isn't confirmed only after the right password", async () => {
    service = makeService({ needsConfirmed: true });
    await signUp();
    const signIn = (password: string) =>
      service.refusal("/sign-in/email", { email: ADA, password });

    expect(await signIn("another-password")).toEqual(
      refusals["wrong password"],
    );
    expect(await signIn(PASSWORD)).toEqual(
      refusals["right password, address not confirmed"],
    );
    expect(service.db.session).toHaveLength(0);
  });
});
