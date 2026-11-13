import type { LibraryItem } from "../api/client";

/** The name people see for each kind of file. */
export const KIND_NAMES: Record<LibraryItem["kind"], string> = {
  pdf: "PDF",
  pptx: "PowerPoint",
  document: "Document",
  image: "Picture",
  recording: "Recording",
};
