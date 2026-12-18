/** Message-tree helpers. Regenerate and edit add siblings; the chat shows one path. */

export interface TreeNode {
  id: string;
  parentId: string | null;
  createdAt: string;
}

/** Root-first path ending at `leafId`. */
export function pathTo<T extends TreeNode>(nodes: Record<string, T>, leafId: string | null): T[] {
  const out: T[] = [];
  const seen = new Set<string>();
  let node = leafId ? nodes[leafId] : undefined;
  while (node && !seen.has(node.id)) {
    seen.add(node.id);
    out.push(node);
    node = node.parentId ? nodes[node.parentId] : undefined;
  }
  return out.reverse();
}

const byAge = (a: TreeNode, b: TreeNode) =>
  a.createdAt < b.createdAt ? -1 : a.createdAt > b.createdAt ? 1 : 0;

/** Children of every node, oldest first. Root messages are under the key "". */
export function childrenIndex<T extends TreeNode>(nodes: Record<string, T>): Map<string, T[]> {
  const index = new Map<string, T[]>();
  for (const n of Object.values(nodes)) {
    const key = n.parentId ?? "";
    const list = index.get(key);
    if (list) list.push(n);
    else index.set(key, [n]);
  }
  for (const list of index.values()) list.sort(byAge);
  return index;
}

/** The leaf reached from `startId` by always taking the newest child. */
export function newestLeaf<T extends TreeNode>(nodes: Record<string, T>, startId: string): string {
  const index = childrenIndex(nodes);
  let id = startId;
  const seen = new Set<string>();
  while (!seen.has(id)) {
    seen.add(id);
    const kids = index.get(id);
    if (!kids?.length) break;
    id = kids[kids.length - 1]!.id;
  }
  return id;
}
