import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { listModels, type EndpointModels, type ModelInfo } from "./api";

export const modelsKey = ["models"] as const;

export function useModels() {
  return useQuery({ queryKey: modelsKey, queryFn: () => listModels(), staleTime: 30_000 });
}

/** Re-probe every endpoint, bypassing the backend's 60 s cache. */
export function useRefreshModels() {
  const qc = useQueryClient();
  const [refreshing, setRefreshing] = useState(false);
  const refresh = useCallback(async () => {
    setRefreshing(true);
    try {
      qc.setQueryData(modelsKey, await listModels(true));
    } finally {
      setRefreshing(false);
    }
  }, [qc]);
  return { refresh, refreshing };
}

export const visibleModels = (e: EndpointModels): ModelInfo[] => e.models.filter((m) => !m.hidden);

/** "262k", "32k", "8k" */
export function formatTokens(n: number): string {
  if (n >= 1000) {
    const k = n / 1000;
    return `${k >= 100 || Number.isInteger(k) ? Math.round(k) : k.toFixed(1)}k`;
  }
  return String(n);
}

/** Find the model a selection points to, if that endpoint is online and lists it. */
export function findModel(
  data: EndpointModels[] | undefined,
  endpointId: string | undefined,
  modelId: string | undefined,
): { entry: EndpointModels; model: ModelInfo } | null {
  const entry = data?.find((e) => e.endpoint.id === endpointId);
  const model = entry?.models.find((m) => m.id === modelId);
  return entry && model && entry.status === "online" ? { entry, model } : null;
}

/** First visible model on the first online endpoint. */
export function firstModel(data: EndpointModels[] | undefined) {
  for (const entry of data ?? []) {
    if (entry.status !== "online") continue;
    const model = visibleModels(entry)[0];
    if (model) return { entry, model };
  }
  return null;
}
