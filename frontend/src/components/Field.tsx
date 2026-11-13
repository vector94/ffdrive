import type { ReactNode } from "react";

/** A form field: its label above it, joined to it by `id`. */
export function Field({ id, label, children, className = "" }: {
  id: string;
  label: string;
  children: ReactNode;
  className?: string;
}) {
  return (
    <div className={`flex flex-col gap-1.5 ${className}`}>
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      {children}
    </div>
  );
}
