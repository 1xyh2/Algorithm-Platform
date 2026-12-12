interface SectionLink {
  id: string;
  label: string;
  visible?: boolean;
}

export function SectionLinks({ label, items }: { label: string; items: SectionLink[] }) {
  return (
    <nav aria-label={label} className="flex flex-wrap items-center gap-x-4 gap-y-1">
      {items.filter((item) => item.visible !== false).map((item) => (
        <a
          key={item.id}
          href={`#${item.id}`}
          className="inline-flex min-h-9 items-center rounded-md text-[14px] font-medium text-[var(--apple-blue)] underline-offset-4 hover:underline"
        >
          {item.label}
        </a>
      ))}
    </nav>
  );
}
