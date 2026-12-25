/**
 * What the screen shows while writes are out: each entity as the server last
 * confirmed it, with the pending writes applied in order.
 */
import {
  matchQuery,
  type Query,
  type QueryClient,
  type QueryKey,
} from "@tanstack/react-query";

/** The fields that a write changes, from the entity as it was before the write. */
export type Change<T> = (entity: T) => Partial<T>;

/** Which cached queries can hold the entity. */
export interface CachedCopies {
  /** Prefix that every cached list of the entity shares. */
  listKey: QueryKey;
  detailKey: (id: string) => QueryKey;
  /** Other pages that show the entity, such as an album with its tracks. */
  isOtherPage?: (queryKey: QueryKey) => boolean;
}

export interface PendingWrite<T> {
  /** The server took the write. Returns each entity as it was before. */
  confirm: () => ReadonlyMap<string, T>;
  /** The write failed. Shows what is left without it. */
  rollBack: () => void;
}

type Entity = { id: string };

interface Ledger {
  copies: CachedCopies;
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

type AnyQuery = Query<unknown, unknown, unknown>;

/** Makes a test for the queries that can hold one of the entities with these ids. */
function holderOf(
  { listKey, detailKey, isOtherPage }: CachedCopies,
  ids: Iterable<string>,
) {
  const keys = [listKey, ...[...ids].map(detailKey)];
  return (query: Pick<AnyQuery, "queryKey">): boolean =>
    keys.some((queryKey) => matchQuery({ queryKey }, query as AnyQuery)) ||
    (isOtherPage?.(query.queryKey) ?? false);
}

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" &&
  value !== null &&
  Object.getPrototypeOf(value) === Object.prototype;

/**
 * A cached response, with `change` applied to each entity in it at any depth.
 * `change` returns an entity that it does not know as it is. A part of the
 * response in which nothing changed stays the same object.
 */
function mapEntities(
  value: unknown,
  change: (entity: Entity) => Entity,
): unknown {
  if (Array.isArray(value)) {
    const mapped = value.map((item) => mapEntities(item, change));
    return mapped.some((item, i) => item !== value[i]) ? mapped : value;
  }
  if (!isPlainObject(value)) return value;
  if (typeof value.id === "string") {
    const changed = change(value as Entity);
    if (changed !== value) return changed;
  }
  const mapped = Object.entries(value).map(
    ([field, part]) => [field, mapEntities(part, change)] as const,
  );
  return mapped.some(([field, part]) => part !== value[field])
    ? Object.fromEntries(mapped)
    : value;
}

/**
 * The fields that the pending writes set, as they are after them all. `settled`
 * is a write that is over; its fields are shown as they are without it.
 */
function shownFields(
  { confirmed, pending }: Ledger,
  settled?: Change<Entity>,
): Partial<Entity> {
  const fields = new Set(settled && Object.keys(settled(confirmed)));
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

/** Change the entities of one query. The data is as old as it was. */
function patchQuery(
  queryClient: QueryClient,
  { queryKey, state }: Pick<AnyQuery, "queryKey" | "state">,
  fields: ReadonlyMap<string, Partial<Entity>>,
) {
  const patched = mapEntities(state.data, (entity) => {
    const patch = fields.get(entity.id);
    return patch ? { ...entity, ...patch } : entity;
  });
  if (patched === state.data) return;
  queryClient.setQueryData(queryKey, patched, {
    updatedAt: state.dataUpdatedAt,
  });
}

/**
 * Show the pending writes in an answer that has just arrived, because the server
 * can have read it before it took them. The query cache calls this on success.
 */
export function showPendingWritesIn(queryClient: QueryClient, query: AnyQuery) {
  const fields = new Map(
    [...ledgersOf(queryClient)]
      .filter(([id, { copies }]) => holderOf(copies, [id])(query))
      .map(([id, ledger]) => [id, shownFields(ledger)]),
  );
  if (fields.size > 0) patchQuery(queryClient, query, fields);
}

/**
 * Show a write before the server confirms it, in every cached list and detail
 * that holds one of the entities. `useOptimisticWrite` calls it and settles it.
 */
export async function showPendingWrite<T extends Entity>(
  queryClient: QueryClient,
  copies: CachedCopies,
  changes: ReadonlyMap<string, Change<T>>,
): Promise<PendingWrite<T>> {
  const known = ledgersOf(queryClient);
  const holds = holderOf(copies, changes.keys());
  /** Newest first: an older copy can miss a change made elsewhere. */
  const cachedCopies = () =>
    queryClient
      .getQueryCache()
      .findAll({ predicate: holds })
      .sort((a, b) => b.state.dataUpdatedAt - a.state.dataUpdatedAt);

  const found = new Map<string, Entity>();
  for (const { state } of cachedCopies()) {
    mapEntities(state.data, (entity) => {
      if (changes.has(entity.id) && !known.has(entity.id)) {
        // A copy inside another resource can lack a field that the write changes.
        found.set(entity.id, { ...entity, ...found.get(entity.id) });
      }
      return entity;
    });
  }
  for (const [id, confirmed] of found) {
    known.set(id, { copies, confirmed, pending: [] });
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
    for (const query of cachedCopies()) {
      patchQuery(queryClient, query, shown);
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
  await queryClient.cancelQueries({
    predicate: (query) => holds(query) && query.state.data !== undefined,
  });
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
