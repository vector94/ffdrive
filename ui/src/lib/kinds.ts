import type { LibraryItem } from "../api/client";

/** 每一类文件给人看的名字。 */
export const KIND_NAMES: Record<LibraryItem["kind"], string> = {
  pdf: "PDF",
  document: "Document",
  image: "Picture",
  recording: "Recording",
};
