export function Orb() {
  return (
    <svg className="orb" viewBox="0 0 160 160" aria-hidden="true">
      <defs>
        <clipPath id="rim">
          <circle r="75" cx="80" cy="80" />
        </clipPath>
        <radialGradient id="glass" cx=".35" cy=".2" r=".8">
          <stop stopColor="#f3f5ff" />
          <stop offset=".35" stopColor="#b6d6ff" />
          <stop offset=".6" stopColor="#b98dfa" />
          <stop offset=".85" stopColor="#5f3dfe" />
          <stop offset="1" stopColor="#b8d7ff" />
        </radialGradient>
        <linearGradient id="flow" x2=".8" y2="1">
          <stop stopColor="#fffcff" />
          <stop offset=".41" stopColor="#9549ff" />
          <stop offset=".58" stopColor="#2646f2" />
          <stop offset=".82" stopColor="#69f0ff" />
          <stop offset="1" stopColor="#cb80ff" />
        </linearGradient>
        <filter id="soft">
          <feGaussianBlur stdDeviation="3" />
        </filter>
      </defs>
      <g clipPath="url(#rim)">
        <rect width="160" height="160" fill="url(#glass)" />
        <path
          fill="url(#flow)"
          filter="url(#soft)"
          d="M-9 24C51-4 35 123 119 51Q162 14 168 7L139 160H0Z"
        />
        <path
          fill="#502dff"
          filter="url(#soft)"
          d="M0 104Q24 35 89 92T162 45L165 139Q85 175 60 101T0 114"
        />
        {Array.from({ length: 36 }, (_, i) => (
          <path
            key={i}
            d={`M-8 ${93 - i * 1.7} Q30 ${35 - i * 1.2} 70 ${81 + i} T166 ${40 + i * 1.5}`}
            fill="none"
            stroke="#fff"
            strokeWidth=".55"
            opacity=".58"
          />
        ))}
        <ellipse
          cx="93"
          cy="26"
          rx="39"
          ry="15"
          transform="rotate(19 93 26)"
          fill="white"
          opacity=".35"
          filter="url(#soft)"
        />
      </g>
    </svg>
  )
}
