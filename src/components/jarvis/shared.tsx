import type { ReactNode } from "react";
import { ArrowUpRight, FlaskConical } from "lucide-react";
export function PageHeading({
  eyebrow,
  title,
  description,
  action,
}: {
  eyebrow: string;
  title: string;
  description: string;
  action?: ReactNode;
}) {
  return (
    <div className="page-heading">
      <div>
        <div className="eyebrow">{eyebrow}</div>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      {action ?? (
        <span className="demo-pill">
          <FlaskConical size={13} /> Modalità demo
        </span>
      )}
    </div>
  );
}
export function Panel({
  title,
  children,
  extra,
  className = "",
}: {
  title: string;
  children: ReactNode;
  extra?: ReactNode;
  className?: string;
}) {
  return (
    <section className={`panel ${className}`}>
      <div className="panel-heading">
        <h2>{title}</h2>
        {extra ?? <ArrowUpRight size={15} />}
      </div>
      {children}
    </section>
  );
}
export function DemoNotice() {
  return (
    <div className="demo-notice">
      <FlaskConical size={15} />
      <span>
        Ambiente dimostrativo. Le modifiche restano nella sessione; nessuna AI o esecuzione reale.
      </span>
    </div>
  );
}
export function Badge({ children, tone = "muted" }: { children: ReactNode; tone?: string }) {
  return <span className={`badge ${tone}`}>{children}</span>;
}
export function date(value: string) {
  return new Date(value).toLocaleString("it-IT", {
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}
