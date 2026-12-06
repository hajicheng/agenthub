export function createApprovalGate(request) {
  const approvals = new Map();
  return (id, name, args) => {
    if (!id) throw new Error("Claude tool approval requires a tool use ID");
    if (!approvals.has(id)) approvals.set(id, request("runtime.approvalRequest", { name, args }));
    return approvals.get(id);
  };
}
