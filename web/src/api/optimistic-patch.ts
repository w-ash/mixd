import type { QueryClient, QueryKey } from "@tanstack/react-query";

/** New field values, by entity id. */
type Changes<T> = ReadonlyMap<string, Partial<T>>;

interface CachedCopies {
  /** Prefix that every cached list of the entity shares. */
  listKey: QueryKey;
  detailKey: (id: string) => QueryKey;
}

type Entity = { id: string };

/** The same list or detail response, with `change` applied to each entity in it. */
function mapEntities(
  cached: unknown,
  change: (entity: Entity) => Entity,
): unknown {
  const body = (cached as { data?: { id?: string; data?: unknown } })?.data;
  if (Array.isArray(body?.data)) {
    return {
      ...(cached as object),
      data: { ...body, data: body.data.map(change) },
    };
  }
  if (body?.id === undefined) return cached;
  return { ...(cached as object), data: change(body as Entity) };
}

/**
 * Show a write before the server confirms it, in every cached list and detail
 * that holds one of the entities. Call it from `onMutate`.
 *
 * Returns the rollback for `onError`. It restores only the fields that still show
 * this change, so a newer write stays on screen, and then reads the truth again.
 */
export async function patchCachedEntities<T extends object>(
  queryClient: QueryClient,
  { listKey, detailKey }: CachedCopies,
  changes: Changes<T>,
): Promise<() => void> {
  const filters = [listKey, ...[...changes.keys()].map(detailKey)].map(
    (queryKey) => ({ queryKey }),
  );
  // A read already in flight would land after the patch and undo it. One that
  // loads a page for the first time must finish.
  await Promise.all(
    filters.map((filter) =>
      queryClient.cancelQueries({
        ...filter,
        predicate: (query) => query.state.data !== undefined,
      }),
    ),
  );

  /** A newer change to the same field takes it over. */
  const isStillShown = (entity: Entity, field: keyof Entity) =>
    entity[field] === (changes.get(entity.id) as Partial<Entity>)?.[field];

  const rollbacks = filters
    .flatMap((filter) => queryClient.getQueriesData(filter))
    .flatMap(([key, cached]) => {
      const before = new Map<string, Partial<Entity>>();
      const next = mapEntities(cached, (entity) => {
        const change = changes.get(entity.id);
        if (!change) return entity;
        const fields = Object.keys(change) as (keyof Entity)[];
        before.set(
          entity.id,
          Object.fromEntries(fields.map((field) => [field, entity[field]])),
        );
        return { ...entity, ...change };
      });
      if (before.size === 0) return [];
      queryClient.setQueryData(key, next);
      return () =>
        queryClient.setQueryData(key, (now: unknown) =>
          mapEntities(now, (entity) => {
            const held = Object.entries(before.get(entity.id) ?? {}).filter(
              ([field]) => isStillShown(entity, field as keyof Entity),
            );
            return { ...entity, ...Object.fromEntries(held) };
          }),
        );
    });
  return () => {
    for (const rollback of rollbacks) rollback();
    // The reads cancelled above must run again. While another write is still
    // out, its own end does that; a read now would hide what it shows.
    const refetchType = queryClient.isMutating() > 1 ? "none" : "active";
    for (const filter of filters) {
      void queryClient.invalidateQueries({ ...filter, refetchType });
    }
  };
}
