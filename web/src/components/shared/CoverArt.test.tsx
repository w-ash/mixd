import { fireEvent, render } from "@testing-library/react";
import { Disc3 } from "lucide-react";
import { describe, expect, it } from "vitest";

import { CoverArt } from "./CoverArt";

const cover = (src: string | null, alt?: string) => (
  <CoverArt src={src} icon={Disc3} alt={alt} className="size-10" />
);

describe("CoverArt", () => {
  it("shows a lazy image, decorative unless the caller names it", () => {
    const { container, rerender, getByAltText } = render(
      cover("https://cdn.example/a.jpg"),
    );

    const img = container.querySelector("img");
    expect(img).toHaveAttribute("src", "https://cdn.example/a.jpg");
    expect(img).toHaveAttribute("alt", "");
    expect(img).toHaveAttribute("loading", "lazy");
    expect(img).toHaveAttribute("referrerpolicy", "no-referrer");

    rerender(cover("https://cdn.example/a.jpg", "Cover of Low Water"));
    expect(getByAltText("Cover of Low Water")).toBeInTheDocument();
  });

  it("shows the icon in the same box when there is no image or it fails", () => {
    const { container, rerender } = render(cover(null));
    const box = container.firstElementChild;
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("svg")).toBeInTheDocument();

    rerender(cover("https://cdn.example/gone.jpg"));
    const img = container.querySelector("img");
    expect(img).toBeInTheDocument();
    if (img) fireEvent.error(img);

    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("svg")).toBeInTheDocument();
    expect(container.firstElementChild).toBe(box);
  });

  it("tries a new address after one that failed", () => {
    const { container, rerender } = render(cover("https://cdn.example/1.jpg"));
    const img = container.querySelector("img");
    if (img) fireEvent.error(img);

    rerender(cover("https://cdn.example/2.jpg"));

    expect(container.querySelector("img")).toHaveAttribute(
      "src",
      "https://cdn.example/2.jpg",
    );
  });
});
