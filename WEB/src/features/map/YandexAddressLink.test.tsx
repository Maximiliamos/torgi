import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { YandexAddressLink, yandexAddressSearchUrl } from "./YandexAddressLink";

describe("user-initiated Yandex address viewing", () => {
  it("finds the building without sending the apartment number", () => {
    const url = new URL(yandexAddressSearchUrl("г. Тверь, ул. Дарвина, д. 4, корп. 2, квартира № 75")!);
    expect(url.origin).toBe("https://yandex.ru");
    expect(url.pathname).toBe("/maps/");
    expect(url.searchParams.get("text")).toBe("г. Тверь, ул. Дарвина, д. 4, корп. 2");
    expect([...url.searchParams.keys()]).toEqual(["text"]);
  });

  it("never treats address text as a URL or query parameters", () => {
    const value = "г. Омск, ул. Ленина & z=1, 4/2";
    const url = new URL(yandexAddressSearchUrl(value)!);
    expect(url.origin).toBe("https://yandex.ru");
    expect(url.searchParams.get("text")).toBe(value);
    expect(url.searchParams.has("z")).toBe(false);
  });

  it("omits a link for missing or unreasonably long addresses", () => {
    for (const address of [null, "", " — ", "Адрес не указан", "а".repeat(501)]) {
      expect(yandexAddressSearchUrl(address)).toBeNull();
    }
    const { container } = render(<YandexAddressLink address={null} />);
    expect(container.querySelector("a")).toBeNull();
  });

  it("uses a separate tab and does not access the provider before a click", () => {
    render(<YandexAddressLink address="Тверь, Дарвина, 4к2" />);
    const link = screen.getByRole("link", { name: "Проверить адрес в Яндекс Картах" });
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(new URL(link.getAttribute("href")!).searchParams.get("text")).toBe("Тверь, Дарвина, 4к2");
  });
});
