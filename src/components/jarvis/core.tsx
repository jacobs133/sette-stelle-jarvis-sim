import type { CoreState } from "@/lib/jarvis/contracts";
export function JarvisCore({
  state = "inattivo",
  small = false,
}: {
  state?: CoreState;
  small?: boolean;
}) {
  return (
    <div
      className={`jarvis-core ${small ? "small" : ""} state-${state}`}
      role="img"
      aria-label={`JARVIS Core: ${state}`}
    >
      <svg viewBox="0 0 400 400" fill="none" aria-hidden="true">
        <defs>
          <radialGradient id="coreGlow">
            <stop stopColor="currentColor" stopOpacity=".14" />
            <stop offset="1" stopColor="currentColor" stopOpacity="0" />
          </radialGradient>
        </defs>
        <circle cx="200" cy="200" r="195" fill="url(#coreGlow)" />
        <g className="core-outer">
          <circle cx="200" cy="200" r="175" stroke="currentColor" strokeOpacity=".16" />
          <circle
            cx="200"
            cy="200"
            r="165"
            stroke="currentColor"
            strokeWidth="2"
            strokeDasharray="1 9"
          />
          {Array.from({ length: 12 }, (_, i) => (
            <path
              key={i}
              d="M200 21V29"
              stroke="currentColor"
              strokeOpacity=".6"
              transform={`rotate(${i * 30} 200 200)`}
            />
          ))}
        </g>
        <g className="core-ring">
          <circle
            cx="200"
            cy="200"
            r="149"
            stroke="currentColor"
            strokeWidth="3"
            strokeDasharray="150 18 35 25 180 45 80 40"
          />
          <circle
            cx="200"
            cy="200"
            r="139"
            stroke="currentColor"
            strokeOpacity=".2"
            strokeDasharray="3 6"
          />
        </g>
        <g className="core-reverse">
          <circle
            cx="200"
            cy="200"
            r="128"
            stroke="currentColor"
            strokeWidth="9"
            strokeDasharray="195 30 100 35 95 60"
            strokeOpacity=".38"
          />
          <circle cx="200" cy="200" r="114" stroke="currentColor" strokeWidth="1" />
          <circle
            cx="200"
            cy="200"
            r="106"
            stroke="currentColor"
            strokeOpacity=".3"
            strokeDasharray="70 40"
          />
        </g>
        <circle
          cx="200"
          cy="200"
          r="92"
          stroke="currentColor"
          strokeWidth="2"
          strokeOpacity=".75"
        />
        <circle cx="200" cy="200" r="85" stroke="currentColor" strokeOpacity=".15" />
        <path
          d="M200 126 264 163V237L200 274 136 237V163Z"
          stroke="currentColor"
          strokeOpacity=".17"
        />
        <path d="m200 145 48 27v56l-48 27-48-27v-56Z" stroke="currentColor" strokeOpacity=".18" />
        <path
          d="m180 184 20-12 20 12v32l-20 12-20-12Z"
          fill="currentColor"
          fillOpacity=".12"
          stroke="currentColor"
        />
        <path d="M200 184v32m-16-24 16 9 16-9" stroke="currentColor" strokeWidth="2" />
        <path d="M14 195h12m348 0h12M195 14v12m0 348v12" stroke="currentColor" strokeOpacity=".6" />
      </svg>
      {!small && (
        <>
          <span className="core-coordinate left">CORE / 01</span>
          <span className="core-coordinate right">LOCAL FIRST</span>
        </>
      )}
    </div>
  );
}
