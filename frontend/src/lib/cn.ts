import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// tailwind-merge must know the role-named type scale, radii and shadows.
const twMerge = extendTailwindMerge({
  extend: {
    theme: {
      radius: ["page", "card", "menu", "menu-item", "popover", "dialog", "tooltip", "input", "button", "button-sm", "nav-item"],
    },
    classGroups: {
      "font-size": [{ text: ["micro", "caption", "label", "body", "body-lg", "title-sm", "title", "title-lg", "display-sm", "display"] }],
      shadow: [{ shadow: ["surface", "page", "menu", "floating", "tooltip"] }],
    },
  },
});

export const cn = (...inputs: ClassValue[]) => twMerge(clsx(inputs));
