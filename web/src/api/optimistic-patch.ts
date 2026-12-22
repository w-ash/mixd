/**
 * What the screen shows while writes are out: each entity as the server last
 * confirmed it, with the pending writes applied in order.
 */
import type { QueryClient, QueryKey } from "@tanstack/react-query";

/** The fields that a write changes, from the entity as it was before the write. */
export type Change<T> = (entity: T) => Partial<T>;

export interface CachedCopies {
  /** Prefix that every cached list of the entity shares. */
  listKey: QueryKey;
  detailKey: (id: string) => QueryKey;
}

export interface PendingWrite<T> {
  /** The server took the write. Returns each entity as it was before. */
  confirm: () => ReadonlyMap<string, T>;
  /** The write failed. Shows what is left without it. */
  rollBack: () => void;
}

type Entity = { id: string };

interface Ledger {
  /** The entity as the server last confirmed it. */
  confirmed: Entity;
  pending: Change<Entity>[];
}

/** The entities with a pending write, by id. */
const ledgers = new WeakMap<QueryClient, Map<string, Ledger>>();

function ledgersOf(queryClient: QueryClient): Map<string, Ledger> {
  const known = ledgers.get(queryClient) ?? new Map<string, Ledger>();
  ledgers.set(queryClient, known);
  return known;
}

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

/** The fields that `change` or a pending write sets, as they are after them all. */
function shownFields(
  { confirmed, pending }: Ledger,
  change: Change<Entity>,
): Partial<Entity> {
  const fields = new Set(Object.keys(change(confirmed)));
  let entity = confirmed;
  for (const write of pending) {
    const patch = write(entity);
    for (const field of Object.keys(patch)) fields.add(field);
    entity = { ...entity, ...patch };
  }
  return Object.fromEntries(
    Object.entries(entity).filter(([field]) => fields.has(field)),
  );
}

/**
 * Show a write before the server confirms it, in every cached list and detail
 * that holds one of the entities. `useOptimisticWrite` calls it and settles it.
 */
export async function showPendingWrite<T extends Entity>(
  queryClient: QueryClient,
  { listKey, detailKey }: CachedCopies,
  changes: ReadonlyMap<string, Change<T>>,
): Promise<PendingWrite<T>> {
  const known = ledgersOf(queryClient);
  const filters = [listKey, ...[...changes.keys()].map(detailKey)].map(
    (queryKey) => ({ queryKey }),
  );
  const cachedCopies = () =>
    filters.flatMap((filter) => queryClient.getQueriesData(filter));

  for (const [, cached] of cachedCopies()) {
    mapEntities(cached, (entity) => {
      if (changes.has(entity.id) && !known.has(entity.id)) {
        known.set(entity.id, { confirmed: entity, pending: [] });
      }
      return entity;
    });
  }
  // An entity that no page holds has nothing to show.
  const writes = [...changes].flatMap(([id, change]) => {
    const ledger = known.get(id);
    return ledger
      ? [{ id, ledger, change: change as unknown as Change<Entity> }]
      : [];
  });
  for (const { ledger, change } of writes) ledger.pending.push(change);

  const show = () => {
    const shown = new Map(
      writes.map(({ id, ledger, change }) => [id, shownFields(ledger, change)]),
    );
    for (const [key, cached] of cachedCopies()) {
      queryClient.setQueryData(
        key,
        mapEntities(cached, (entity) => ({
          ...entity,
          ...shown.get(entity.id),
        })),
      );
    }
  };
  const settle = () => {
    for (const { id, ledger, change } of writes) {
      ledger.pending.splice(ledger.pending.indexOf(change), 1);
      if (ledger.pending.length === 0) known.delete(id);
    }
  };

  // A read already in flight would land after the write and hide it. One that
  // loads a page for the first time must finish.
  await Promise.all(
    filters.map((filter) =>
      queryClient.cancelQueries({
        ...filter,
        predicate: (query) => query.state.data !== undefined,
      }),
    ),
  );
  show();

  return {
    confirm: () => {
      const before = new Map(
        writes.map(({ id, ledger }) => [id, ledger.confirmed as T]),
      );
      for (const { ledger, change } of writes) {
        ledger.confirmed = {
          ...ledger.confirmed,
          ...change(ledger.confirmed),
        };
      }
      settle();
      return before;
    },
    rollBack: () => {
      settle();
      show();
    },
  };
}
