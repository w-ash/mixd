import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "react-router";

import { useDuplicateWorkflowApiV1WorkflowsWorkflowIdDuplicatePost } from "#/api/generated/workflows/workflows";
import { toasts } from "#/lib/toasts";
import { writeWorkflowDetail } from "#/lib/workflow-queries";

/** Copy a workflow, then open the copy in the editor. */
export function useDuplicateWorkflow() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  return useDuplicateWorkflowApiV1WorkflowsWorkflowIdDuplicatePost({
    mutation: {
      onSuccess: async (res) => {
        if (res.status !== 201) return;
        await writeWorkflowDetail(
          queryClient,
          res.data.id,
          res.data,
          res.headers,
        );
        toasts.success("Workflow duplicated");
        navigate(`/workflows/${res.data.id}/edit`);
      },
      meta: { errorLabel: "Failed to duplicate workflow" },
    },
  });
}
