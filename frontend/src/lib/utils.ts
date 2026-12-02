import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function parseUtcDate(dateInput?: string | Date): Date {
  if (!dateInput) return new Date();
  if (dateInput instanceof Date) return dateInput;
  // If string does not have timezone info ('Z' or +HH:MM), treat as UTC
  const str = String(dateInput).trim();
  const hasTz = str.endsWith('Z') || /[+-]\d{2}(:\d{2})?$/.test(str);
  return new Date(hasTz ? str : `${str}Z`);
}

export function formatLocalTime(
  dateInput?: string | Date,
  options?: Intl.DateTimeFormatOptions
): string {
  const d = parseUtcDate(dateInput);
  if (isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], options);
}

