/** Scrolls a list, and only the list, so that its current item ([aria-current="true"]) is in view. Unlike
 * scrollIntoView, which also scrolls the page, the page never moves. */
export function scrollIntoContainer(container: HTMLElement | null): void {
  const item = container?.querySelector<HTMLElement>('[aria-current="true"]');
  if (!container || !item) return;
  const outer = container.getBoundingClientRect();
  const inner = item.getBoundingClientRect();
  if (inner.top < outer.top) container.scrollTop -= outer.top - inner.top;
  else if (inner.bottom > outer.bottom) container.scrollTop += inner.bottom - outer.bottom;
  if (inner.left < outer.left) container.scrollLeft -= outer.left - inner.left;
  else if (inner.right > outer.right) container.scrollLeft += inner.right - outer.right;
}
