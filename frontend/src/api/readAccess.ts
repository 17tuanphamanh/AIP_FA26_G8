import { type QueryKey, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiError } from "./errors.ts";

/**
 * A definitive refusal is sticky for this exact read identity. QueryClient may retain old
 * data after an error; a later transient failure must not make that data actionable again.
 * The tiny marker survives remounts and is removed by logout's QueryClient.clear().
 */
export function useReadAccess(key: QueryKey, definitive: (error: ApiError) => boolean) {
  const client = useQueryClient();
  const markerKey = ["read-access", ...key] as const;
  const marker = useQuery<ApiError | null>({
    queryKey: markerKey, queryFn: async () => null, enabled: false, staleTime: Infinity, gcTime: Infinity,
  }).data;

  async function read<T>(load: () => Promise<T>, signal: AbortSignal): Promise<T> {
    try {
      const fresh = await load();
      if (!signal.aborted && client.getQueryData<ApiError | null>(markerKey)) {
        // Replace retained data with the actual validated GET before unlocking the view.
        client.setQueryData(key, fresh);
        client.setQueryData(markerKey, null);
      }
      return fresh;
    } catch (error) {
      if (!signal.aborted && error instanceof ApiError && definitive(error)) client.setQueryData(markerKey, error);
      throw error;
    }
  }

  return { denial: marker ?? undefined, read, denied: () => !!client.getQueryData<ApiError | null>(markerKey) };
}
