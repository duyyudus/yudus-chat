import { settingsKey } from "@/features/chat/actions";
import { queryClient } from "@/lib/queryClient";

/** After the app's skills changed: the list here, each chat's, and the switches in Settings. */
export function refreshSkills() {
  for (const queryKey of [["skills"], ["chat-skills"], settingsKey])
    void queryClient.invalidateQueries({ queryKey });
}
