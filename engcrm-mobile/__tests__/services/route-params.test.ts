import { routeId, unsafeApiPath } from "../../services/route-params";

describe("routeId", () => {
  it("accepts a plain positive whole number", () => {
    expect(routeId("42")).toBe(42);
    expect(routeId(["7", "8"])).toBe(7);
  });

  it.each(["", "0", "-5", "1e3", "0x10", " 5", "5 ", "3.0", "1/../../users", "NaN", "12345678901234"])(
    "refuses %p", (raw) => {
      expect(routeId(raw)).toBeNull();
    });

  it("refuses a missing value", () => {
    expect(routeId(undefined)).toBeNull();
  });
});

describe("unsafeApiPath", () => {
  it.each(["/api/contacts/5", "/api/contact-feed/person/5/date", "/api/contacts?q=a.b", "/api/files/report.v2"])(
    "lets %p through", (url) => {
      expect(unsafeApiPath(url)).toBe(false);
    });

  it.each([
    "/api/contacts/1/../../users",
    "/api/contacts/./5",
    "/api/contacts/1%2F..%2Fusers",
    "/api/contacts/%2e%2e/users",
    "/api/contacts/1\\..\\users",
    "https://elsewhere.example/api/contacts/5",
    "//elsewhere.example/api",
  ])("refuses %p", (url) => {
    expect(unsafeApiPath(url)).toBe(true);
  });
});
