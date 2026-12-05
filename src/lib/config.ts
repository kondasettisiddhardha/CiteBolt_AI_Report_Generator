import { useEffect, useState } from "react";
import { API_BASE } from "@/lib/api";

export interface PublicConfig {
  support_email: string;
  enable_citebolt_preset: boolean;
  enable_college_template: boolean;
  allow_public_long_reports: boolean;
  daily_run_limit: number;
  max_public_template_sections: number;
  run_retention_days: number;
}

const DEFAULT_CONFIG: PublicConfig = {
  support_email: "",
  enable_citebolt_preset: false,
  enable_college_template: true,
  allow_public_long_reports: true,
  daily_run_limit: 3,
  max_public_template_sections: 25,
  run_retention_days: 0,
};

let cachedConfig: PublicConfig | null = null;
let inflight: Promise<PublicConfig> | null = null;

export async function fetchPublicConfig(): Promise<PublicConfig> {
  if (cachedConfig) return cachedConfig;
  if (inflight) return inflight;
  inflight = fetch(`${API_BASE}/api/config`, { credentials: "include" })
    .then(async (res) => {
      if (!res.ok) return DEFAULT_CONFIG;
      const data = await res.json();
      const parsed: PublicConfig = {
        support_email: typeof data?.support_email === "string" ? data.support_email : "",
        enable_citebolt_preset: Boolean(data?.enable_citebolt_preset),
        enable_college_template:
          typeof data?.enable_college_template === "boolean"
            ? data.enable_college_template
            : true,
        allow_public_long_reports:
          typeof data?.allow_public_long_reports === "boolean"
            ? data.allow_public_long_reports
            : true,
        daily_run_limit:
          typeof data?.daily_run_limit === "number" ? data.daily_run_limit : 3,
        max_public_template_sections:
          typeof data?.max_public_template_sections === "number"
            ? data.max_public_template_sections
            : 25,
        run_retention_days:
          typeof data?.run_retention_days === "number" ? data.run_retention_days : 0,
      };
      cachedConfig = parsed;
      return parsed;
    })
    .catch(() => DEFAULT_CONFIG)
    .finally(() => {
      inflight = null;
    });
  return inflight;
}

export function usePublicConfig(): PublicConfig {
  const [config, setConfig] = useState<PublicConfig>(() => cachedConfig ?? DEFAULT_CONFIG);

  useEffect(() => {
    let active = true;
    void fetchPublicConfig().then((cfg) => {
      if (active) setConfig(cfg);
    });
    return () => {
      active = false;
    };
  }, []);

  return config;
}
