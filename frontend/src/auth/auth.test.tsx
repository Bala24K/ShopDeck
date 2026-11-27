import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthGate } from "./AuthGate";
import { useAuth } from "./AuthContext";
import { getToken, setToken } from "./session";
import { api, eventStreamUrl } from "../api/client";
import { searchEventsUrl } from "../components/research/api";
import { mockFetch, renderWithQuery } from "../test/utils";

beforeEach(() => setToken(null));
afterEach(() => { vi.unstubAllGlobals(); setToken(null); });

const ALICE = { id: "u1", email: "alice@example.com", role: "user" };
const TOKEN = { access_token: "jwt-alice", token_type: "bearer", user_id: "u1", email: ALICE.email, role: "user" };

function Probe() {
  const auth = useAuth();
  return <p>app visible · {auth.user ? auth.user.email : "anonymous"}</p>;
}

describe("API client", () => {
  it("sends the bearer token on every request and in event-stream URLs", async () => {
    const calls = mockFetch({ "GET /stores": () => [] });
    setToken("jwt-123");
    await api.listStores();
    expect(new Headers(calls[0].init?.headers).get("Authorization")).toBe("Bearer jwt-123");
    expect(eventStreamUrl()).toContain("access_token=jwt-123");
    expect(searchEventsUrl("s1")).toMatch(/\/discover\/search\/s1\/events\?access_token=jwt-123$/);
  });

  it("sends no Authorization header without a token", async () => {
    const calls = mockFetch({ "GET /stores": () => [] });
    await api.listStores();
    expect(new Headers(calls[0].init?.headers).has("Authorization")).toBe(false);
    expect(eventStreamUrl()).not.toContain("access_token");
  });

  it("drops the token when the server rejects it", async () => {
    mockFetch({ "GET /stores": () => new Response(JSON.stringify({ detail: "Invalid or expired security token" }), { status: 401 }) });
    setToken("expired");
    await expect(api.listStores()).rejects.toThrow("Invalid or expired security token");
    expect(getToken()).toBeNull();
  });
});

describe("AuthGate", () => {
  it("shows the sign-in screen when the server requires auth, then the app after signing in", async () => {
    const calls = mockFetch({
      "GET /auth/config": () => ({ auth_required: true }),
      "POST /auth/login": () => TOKEN,
      "GET /auth/me": () => ALICE,
    });
    renderWithQuery(<AuthGate><Probe /></AuthGate>);
    expect(await screen.findByRole("heading", { name: "Sign in to ShopDeck" })).toBeInTheDocument();
    expect(screen.queryByText(/app visible/)).not.toBeInTheDocument();

    await userEvent.type(screen.getByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "longpassword");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("app visible · alice@example.com")).toBeInTheDocument();
    expect(getToken()).toBe("jwt-alice");
    const meCall = calls.find((c) => c.url.pathname === "/auth/me");
    expect(new Headers(meCall?.init?.headers).get("Authorization")).toBe("Bearer jwt-alice");
  });

  it("registration never sends a role", async () => {
    const calls = mockFetch({
      "GET /auth/config": () => ({ auth_required: true }),
      "POST /auth/register": () => TOKEN,
      "GET /auth/me": () => ALICE,
    });
    renderWithQuery(<AuthGate><Probe /></AuthGate>);
    await userEvent.click(await screen.findByRole("button", { name: "Create an account" }));
    await userEvent.type(screen.getByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "longpassword");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    await screen.findByText(/app visible/);
    const body = JSON.parse(String(calls.find((c) => c.url.pathname === "/auth/register")?.init?.body));
    expect(body).toEqual({ email: "alice@example.com", password: "longpassword" });
  });

  it("shows the server's reason when sign-in fails", async () => {
    mockFetch({
      "GET /auth/config": () => ({ auth_required: true }),
      "POST /auth/login": () => new Response(JSON.stringify({ detail: "Invalid email or password" }), { status: 401 }),
    });
    renderWithQuery(<AuthGate><Probe /></AuthGate>);
    await userEvent.type(await screen.findByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "wrongpass");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password");
  });

  it("in local development mode the app shows without signing in", async () => {
    mockFetch({ "GET /auth/config": () => ({ auth_required: false }) });
    renderWithQuery(<AuthGate><Probe /></AuthGate>);
    expect(await screen.findByText("app visible · anonymous")).toBeInTheDocument();
  });

  it("a stored token that the server rejects brings back the sign-in screen", async () => {
    setToken("revoked");
    mockFetch({
      "GET /auth/config": () => ({ auth_required: true }),
      "GET /auth/me": () => new Response(JSON.stringify({ detail: "Authenticated user no longer exists" }), { status: 401 }),
    });
    renderWithQuery(<AuthGate><Probe /></AuthGate>);
    expect(await screen.findByRole("heading", { name: "Sign in to ShopDeck" })).toBeInTheDocument();
    await waitFor(() => expect(getToken()).toBeNull());
  });
});
