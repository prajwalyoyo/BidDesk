import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function base({ size = 18, ...props }: IconProps) {
  return {
    width: size,
    height: size,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.8,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
    ...props,
  };
}

export const PlusIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M12 5v14M5 12h14" />
  </svg>
);
export const PaperclipIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M21 11.5l-8.7 8.7a5 5 0 01-7.1-7.1l9-9a3.3 3.3 0 014.7 4.7l-9 9a1.7 1.7 0 01-2.4-2.4l8-8" />
  </svg>
);
export const SendIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M12 19V5M5.5 11.5L12 5l6.5 6.5" />
  </svg>
);
export const DownloadIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M12 4v11M7.5 11l4.5 4.5L16.5 11M5 20h14" />
  </svg>
);
export const CloseIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M6 6l12 12M18 6L6 18" />
  </svg>
);
export const MenuIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M4 7h16M4 12h16M4 17h16" />
  </svg>
);
export const ActivityIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M3 12h4l2.2-6 4.2 12 2.3-6H21" />
  </svg>
);
export const FileIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M7 3h7l5 5v13H7zM14 3v5h5M10 13h5M10 17h5" />
  </svg>
);
export const SettingsIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M4 7h10M18 7h2M4 17h2M10 17h10M14 5v4M8 15v4" />
  </svg>
);
export const CheckIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M5 12.5l4.3 4.3L19 7" />
  </svg>
);
export const TrashIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M4 7h16M9 7V4h6v3M6.5 7l.8 13h9.4l.8-13M10 11v5M14 11v5" />
  </svg>
);
export const ShieldIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M12 3l7 3v5.5c0 4.4-2.8 8-7 9.5-4.2-1.5-7-5.1-7-9.5V6z" />
    <path d="M9 12l2.2 2.2L15.3 10" />
  </svg>
);
export const LockIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <rect x="5" y="11" width="14" height="9" rx="2" />
    <path d="M8 11V8a4 4 0 018 0v3" />
  </svg>
);
export const ArrowUpRightIcon = (props: IconProps) => (
  <svg {...base(props)}>
    <path d="M7 17L17 7M8 7h9v9" />
  </svg>
);
