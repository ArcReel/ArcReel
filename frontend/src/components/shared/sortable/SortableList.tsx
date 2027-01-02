import { createContext, useCallback, useContext, useLayoutEffect, useMemo, useRef, type ComponentProps, type ReactNode } from "react";
import {
  DndContext,
  MouseSensor,
  TouchSensor,
  closestCenter,
  useSensor,
  useSensors,
  type Announcements,
  type DragEndEvent,
  type DragStartEvent,
  type Modifier,
  type UniqueIdentifier,
} from "@dnd-kit/core";
import {
  SortableContext,
  horizontalListSortingStrategy,
  rectSortingStrategy,
  sortableKeyboardCoordinates,
  useSortable,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { mergeProps } from "@base-ui/react/merge-props";
import { useRender } from "@base-ui/react/use-render";
import { GripVertical } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { BufferedKeyboardSensor } from "./BufferedKeyboardSensor";

export interface SortableMove<Id extends UniqueIdentifier> {
  id: Id;
  from: number;
  to: number;
  ids: Id[];
}

interface SortableListContextValue {
  ids: readonly UniqueIdentifier[];
  disabled: boolean;
  tryMove: (id: UniqueIdentifier, to: number) => boolean;
  allows: (id: UniqueIdentifier, to: number) => boolean;
}

const SortableListContext = createContext<SortableListContextValue | null>(null);

function useListContext(component: string): SortableListContextValue {
  const context = useContext(SortableListContext);
  if (!context) throw new Error(`${component} 必须放在 SortableList 内`);
  return context;
}

function movedIds<Id extends UniqueIdentifier>(ids: readonly Id[], from: number, to: number): Id[] {
  const next = [...ids];
  const [moved] = next.splice(from, 1);
  next.splice(to, 0, moved);
  return next;
}

const lockToVertical: Modifier = ({ transform }) => ({ ...transform, x: 0 });
const lockToHorizontal: Modifier = ({ transform }) => ({ ...transform, y: 0 });
const VERTICAL_MODIFIERS: Modifier[] = [lockToVertical];
const HORIZONTAL_MODIFIERS: Modifier[] = [lockToHorizontal];
const GRID_MODIFIERS: Modifier[] = [];
const MOUSE_SENSOR_OPTIONS = { activationConstraint: { distance: 4 } };
const TOUCH_SENSOR_OPTIONS = { activationConstraint: { delay: 220, tolerance: 6 } };
const KEYBOARD_SENSOR_OPTIONS = { coordinateGetter: sortableKeyboardCoordinates };

interface SortableListProps<Id extends UniqueIdentifier> {
  ids: readonly Id[];
  onMove: (move: SortableMove<Id>) => void;
  canMove?: (move: SortableMove<Id>) => boolean;
  getName: (id: Id) => string;
  orientation?: "vertical" | "horizontal" | "grid";
  disabled?: boolean;
  onActiveChange?: (id: Id | null) => void;
  children: ReactNode;
}

function ActiveSortableDnd<Id extends UniqueIdentifier>({
  ids,
  getName,
  orientation,
  context,
  onActiveChange,
  children,
}: {
  ids: readonly Id[];
  getName: (id: Id) => string;
  orientation: "vertical" | "horizontal" | "grid";
  context: SortableListContextValue;
  onActiveChange?: (id: Id | null) => void;
  children: ReactNode;
}) {
  const { t } = useTranslation("common");
  const sensors = useSensors(
    useSensor(MouseSensor, MOUSE_SENSOR_OPTIONS),
    useSensor(TouchSensor, TOUCH_SENSOR_OPTIONS),
    useSensor(BufferedKeyboardSensor, KEYBOARD_SENSOR_OPTIONS),
  );

  const getNameRef = useRef(getName);
  const contextRef = useRef(context);
  const idsRef = useRef(ids);
  const onActiveChangeRef = useRef(onActiveChange);
  useLayoutEffect(() => {
    getNameRef.current = getName;
    contextRef.current = context;
    idsRef.current = ids;
    onActiveChangeRef.current = onActiveChange;
  });

  const lastOverId = useRef<UniqueIdentifier | null>(null);
  const accessibility = useMemo(() => {
    const name = (id: UniqueIdentifier) => getNameRef.current(id as Id);
    const position = (id: UniqueIdentifier) => idsRef.current.indexOf(id as Id) + 1;
    const announcements: Announcements = {
      onDragStart: ({ active }) => {
        lastOverId.current = active.id;
        return t("sortable_picked_up", { name: name(active.id), position: position(active.id), total: idsRef.current.length });
      },
      onDragOver: ({ active, over }) => {
        if (!over || over.id === lastOverId.current) return undefined;
        lastOverId.current = over.id;
        return t("sortable_moved", { name: name(active.id), position: position(over.id), total: idsRef.current.length });
      },
      onDragEnd: ({ active, over }) => {
        if (!over) return t("sortable_cancelled", { name: name(active.id), position: position(active.id) });
        const to = idsRef.current.indexOf(over.id as Id);
        if (over.id !== active.id && !contextRef.current.allows(active.id, to)) {
          return t("sortable_rejected", { name: name(active.id), position: position(active.id) });
        }
        return t("sortable_dropped", { name: name(active.id), position: to + 1, total: idsRef.current.length });
      },
      onDragCancel: ({ active }) => t("sortable_cancelled", { name: name(active.id), position: position(active.id) }),
    };
    return {
      announcements,
      screenReaderInstructions: { draggable: t("sortable_instructions") },
    };
  }, [t]);

  const handleDragStart = useCallback(({ active }: DragStartEvent) => {
    onActiveChangeRef.current?.(active.id as Id);
  }, []);

  const handleDragEnd = useCallback(({ active, over }: DragEndEvent) => {
    onActiveChangeRef.current?.(null);
    if (!over || over.id === active.id) return;
    contextRef.current.tryMove(active.id, idsRef.current.indexOf(over.id as Id));
  }, []);

  const handleDragCancel = useCallback(() => {
    onActiveChangeRef.current?.(null);
  }, []);

  const sortableItems = useMemo(() => [...ids], [ids]);
  const modifiers = orientation === "grid" ? GRID_MODIFIERS : orientation === "vertical" ? VERTICAL_MODIFIERS : HORIZONTAL_MODIFIERS;
  const strategy =
    orientation === "grid"
      ? rectSortingStrategy
      : orientation === "vertical"
        ? verticalListSortingStrategy
        : horizontalListSortingStrategy;

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={closestCenter}
      modifiers={modifiers}
      accessibility={accessibility}
      onDragStart={handleDragStart}
      onDragEnd={handleDragEnd}
      onDragCancel={handleDragCancel}
    >
      <SortableContext items={sortableItems} strategy={strategy}>
        {children}
      </SortableContext>
    </DndContext>
  );
}

export function SortableList<Id extends UniqueIdentifier>({
  ids,
  onMove,
  canMove,
  getName,
  orientation = "vertical",
  disabled = false,
  onActiveChange,
  children,
}: SortableListProps<Id>) {
  const onMoveRef = useRef(onMove);
  const canMoveRef = useRef(canMove);
  useLayoutEffect(() => {
    onMoveRef.current = onMove;
    canMoveRef.current = canMove;
  });

  const context = useMemo<SortableListContextValue>(() => {
    const plan = (id: UniqueIdentifier, to: number): SortableMove<Id> | null => {
      const from = ids.indexOf(id as Id);
      if (disabled || from < 0 || to < 0 || to >= ids.length || from === to) return null;
      const move = { id: id as Id, from, to, ids: movedIds(ids, from, to) };
      const check = canMoveRef.current;
      return check && !check(move) ? null : move;
    };
    return {
      ids,
      disabled,
      allows: (id, to) => plan(id, to) !== null,
      tryMove: (id, to) => {
        const move = plan(id, to);
        if (move) onMoveRef.current(move);
        return move !== null;
      },
    };
  }, [ids, disabled]);

  if (disabled) {
    return <SortableListContext.Provider value={context}>{children}</SortableListContext.Provider>;
  }

  return (
    <SortableListContext.Provider value={context}>
      <ActiveSortableDnd
        ids={ids}
        getName={getName}
        orientation={orientation}
        context={context}
        onActiveChange={onActiveChange}
      >
        {children}
      </ActiveSortableDnd>
    </SortableListContext.Provider>
  );
}

type SortableState = ReturnType<typeof useSortable>;

const SortableItemContext = createContext<SortableState | null>(null);

type SortableItemProps = Omit<useRender.ComponentProps<"li">, "id"> & { id: UniqueIdentifier };

function SortableItemPlain({ render, ...props }: Omit<SortableItemProps, "id">) {
  const element = useRender({
    defaultTagName: "li",
    render,
    props: mergeProps<"li">({ style: { position: "relative" } } as ComponentProps<"li">, props),
  });
  return <SortableItemContext.Provider value={null}>{element}</SortableItemContext.Provider>;
}

function SortableItemDraggable({ id, render, ...props }: SortableItemProps) {
  const { t } = useTranslation("common");
  const sortable = useSortable({ id, attributes: { roleDescription: t("sortable_role_description") } });
  const element = useRender({
    defaultTagName: "li",
    render,
    ref: sortable.setNodeRef,
    props: mergeProps<"li">(
      {
        style: {
          transform: CSS.Translate.toString(sortable.transform),
          transition: sortable.transition,
          position: "relative",
          zIndex: sortable.isDragging ? 1 : undefined,
        },
        "data-dragging": sortable.isDragging ? "" : undefined,
      } as ComponentProps<"li">,
      props,
    ),
  });
  return <SortableItemContext.Provider value={sortable}>{element}</SortableItemContext.Provider>;
}

export function SortableItem({ id, render, ...props }: SortableItemProps) {
  const list = useContext(SortableListContext);
  if (list?.disabled) {
    return <SortableItemPlain render={render} {...props} />;
  }
  return <SortableItemDraggable id={id} render={render} {...props} />;
}

export function SortableHandle({ label }: { label: string }) {
  const sortable = useContext(SortableItemContext);
  const { disabled } = useListContext("SortableHandle");
  if (!sortable) {
    if (!disabled) throw new Error("SortableHandle 必须放在 SortableItem 内");
    return (
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={label}
        disabled
        className="cursor-grab data-dragging:cursor-grabbing"
      >
        <GripVertical aria-hidden />
      </Button>
    );
  }
  const { setActivatorNodeRef, attributes, listeners, isDragging } = sortable;
  return (
    <Button
      ref={setActivatorNodeRef}
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      disabled={disabled}
      className="cursor-grab data-dragging:cursor-grabbing"
      data-dragging={isDragging ? "" : undefined}
      {...attributes}
      {...listeners}
    >
      <GripVertical aria-hidden />
    </Button>
  );
}

export function useSortableMove(id: UniqueIdentifier) {
  const { ids, allows, tryMove } = useListContext("useSortableMove");
  const index = ids.indexOf(id);
  return {
    index,
    canMoveBy: (offset: number) => allows(id, index + offset),
    moveBy: (offset: number) => tryMove(id, index + offset),
  };
}
