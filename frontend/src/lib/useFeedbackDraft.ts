"use client";

import { useLayoutEffect, useState, useSyncExternalStore } from "react";
import { requestFeedback, validateEditedFeedback } from "./feedback";
import {
  createFeedbackDraftController,
  feedbackDraftActions,
  prepareFeedbackSelection,
} from "./feedback-draft-state";
import type { FeedbackDraftSelection, FeedbackDraftState } from "./feedback-draft-state";

export function useFeedbackDraft(input: FeedbackDraftSelection) {
  const [controller] = useState(() => createFeedbackDraftController({ requestFeedback, validateEditedFeedback }));
  const selection = prepareFeedbackSelection(input);
  const snapshot = useSyncExternalStore(controller.subscribe, controller.getSnapshot, controller.getSnapshot);

  useLayoutEffect(() => {
    controller.connect();
    return controller.disconnect;
  }, [controller]);

  useLayoutEffect(() => {
    controller.select(selection);
  }, [controller, selection]);

  // Render may be ahead of commit. In that case neither the old draft nor its actions
  // belong to these props. Keep render pure so an abandoned render cannot cancel live work.
  const committed = snapshot.selection?.key === selection.key ? snapshot : null;
  const draft: FeedbackDraftState = committed?.draft ?? {
    phase: selection.status === "ready" ? "idle" : "unavailable",
  };

  return {
    selection,
    draft,
    ...feedbackDraftActions(committed),
    generate: () => { if (committed) return controller.generate(committed); },
    validate: () => { if (committed) return controller.validate(committed); },
    editText: (text: string) => { if (committed) controller.editText(committed, text); },
    reset: () => { if (committed) controller.reset(committed); },
    clear: () => { if (committed) controller.clear(committed); },
    cancel: () => { if (committed) controller.cancel(committed); },
    confirm: () => { if (committed) controller.confirm(committed); },
  };
}
