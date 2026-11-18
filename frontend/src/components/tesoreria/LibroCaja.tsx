import { useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  ArrowDownCircle, ArrowUpCircle, EyeOff, Flag, Landmark, Lock, MessageSquare, Pencil, Plus, RotateCcw, Search, Trash2, Wallet, X,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Checkbox } from '@/components/ui/checkbox';
import { Switch } from '@/components/ui/switch';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { DecimalInput } from '@/components/shared/DecimalInput';
import { LoadingSpinner } from '@/components/shared/LoadingSpinner';
import { StatCard } from '@/components/shared/StatCard';
import { useConfirm } from '@/components/shared/ConfirmDialog';
import { useToast } from '@/hooks/use-toast';
import {
  actualizarCobro, createComentarioCaja, createMovimientoCaja, deleteComentarioCaja, deleteMovimientoCaja, descartarLineasCaja,
  getLibroCaja, restaurarLineasCaja, setInicioLibroCaja, updateMovimientoCaja,
} from '@/services/api';
import { MEDIOS_PAGO } from '@/lib/cierre';
import { cn, decimalATexto, formatCLP, formatFecha, hoyISO, parseDecimal, type RangoFecha } from '@/lib/utils';
import { CierreCajaPanel, type Cierre } from './CierreCaja';

interface Comentario { id: number; texto: string; creado: string; usuario: string }

type Origen = 'pedido' | 'factura' | 'manual';
type Estado = 'todos' | 'por_confirmar' | 'con_comentarios' | 'abiertos';

interface Linea {
  clave: string;
  fecha: string;
  descripcion: string;
  origen: Origen;
  entrada: number;
  salida: number;
  saldo: number;
  editable: boolean;
  cerrado: boolean;
  ref: Record<string, number | string>;
  categoria?: string;
  comentario?: string;
  medio?: string;
  receptor?: string;
  automatico?: boolean;
  comentarios: Comentario[];
  descartado: boolean;
  descarte?: { motivo: string; usuario: string; creado: string };
}

interface Libro {
  saldo_anterior: number;
  total_entradas: number;
  total_salidas: number;
  saldo_final: number;
  movimientos: Linea[];
  categorias: { value: string; label: string }[];
  cierre: Cierre | null;
  descartados: number;
  inicio: string | null;
}

const ETIQUETA_ORIGEN: Record<Origen, string> = { pedido: 'Pedido', factura: 'Factura', manual: 'Manual' };
const VACIO = { fecha: hoyISO(), monto: '', descripcion: '', categoria: 'otro', comentario: '' };
const FILTROS_VACIOS = { texto: '', origen: 'todos', tipo: 'todos', categoria: 'todas', estado: 'todos' as Estado };

// Minúsculas y sin tildes, para buscar "credito" y encontrar "Crédito".
const normalizar = (t: string) => t.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
const nombreMedio = (v?: string) => MEDIOS_PAGO.find((m) => m.value === v)?.label ?? v ?? '';

export function LibroCaja({ rango }: { rango: RangoFecha }) {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { confirm, dialog: confirmDialog } = useConfirm();
  const [receptor, setReceptor] = useState<'todos' | 'empresa'>('todos');
  const [filtros, setFiltros] = useState(FILTROS_VACIOS);
  const [editando, setEditando] = useState<{ id?: number; tipo: 'entrada' | 'salida' } | null>(null);
  const [form, setForm] = useState(VACIO);
  const [guardando, setGuardando] = useState(false);
  const [abierta, setAbierta] = useState<string | null>(null);
  const [nuevo, setNuevo] = useState('');
  const [confirmando, setConfirmando] = useState<Linea | null>(null);
  const [formCobro, setFormCobro] = useState({ fecha: '', medio: 'transferencia', receptor: 'vendedor' });
  const [verDescartados, setVerDescartados] = useState(false);
  const [seleccion, setSeleccion] = useState<Set<string>>(new Set());
  const [descartando, setDescartando] = useState<string[] | null>(null);
  const [motivo, setMotivo] = useState('');
  const [editInicio, setEditInicio] = useState<string | null>(null);

  const q = useQuery({
    queryKey: ['libro-caja', rango.desde, rango.hasta, receptor, verDescartados],
    queryFn: async () => (await getLibroCaja({
      desde: rango.desde, hasta: rango.hasta, receptor, ...(verDescartados ? { descartados: '1' } : {}),
    })).data as Libro,
  });
  const libro = q.data;
  const categorias = useMemo(() => libro?.categorias ?? [], [libro]);
  const nombreCategoria = (v?: string) => categorias.find((c) => c.value === v)?.label ?? v ?? '';
  const filtrar = (cambio: Partial<typeof FILTROS_VACIOS>) => setFiltros((f) => ({ ...f, ...cambio }));
  const hayFiltros = JSON.stringify(filtros) !== JSON.stringify(FILTROS_VACIOS);

  const todas = useMemo(() => libro?.movimientos ?? [], [libro]);
  const porConfirmar = todas.filter((l) => l.automatico && !l.descartado).length;
  const lineas = useMemo(() => {
    const texto = normalizar(filtros.texto.trim());
    const digitos = filtros.texto.replace(/[^\d]/g, '');
    const nombreCat = (v?: string) => categorias.find((c) => c.value === v)?.label ?? '';
    return todas.filter((l) => {
      if (filtros.origen !== 'todos' && l.origen !== filtros.origen) return false;
      if (filtros.tipo === 'entradas' && !(l.entrada > 0)) return false;
      if (filtros.tipo === 'salidas' && !(l.salida > 0)) return false;
      if (filtros.categoria !== 'todas' && l.categoria !== filtros.categoria) return false;
      if (filtros.estado === 'por_confirmar' && !l.automatico) return false;
      if (filtros.estado === 'con_comentarios' && l.comentarios.length === 0) return false;
      if (filtros.estado === 'abiertos' && l.cerrado) return false;
      if (!texto) return true;
      const campos = [l.descripcion, l.comentario, nombreCat(l.categoria), nombreMedio(l.medio),
        ETIQUETA_ORIGEN[l.origen], ...l.comentarios.map((c) => c.texto)];
      if (campos.some((c) => c && normalizar(c).includes(texto))) return true;
      // "24000" o "24.000" encuentran un movimiento de $24.000.
      return digitos.length >= 3 && String(Math.round(l.entrada || l.salida)).includes(digitos);
    });
  }, [todas, filtros, categorias]);
  const contables = lineas.filter((l) => !l.descartado);
  const sumaEntradas = contables.reduce((t, l) => t + l.entrada, 0);
  const sumaSalidas = contables.reduce((t, l) => t + l.salida, 0);
  const porClave = useMemo(() => new Map(todas.map((l) => [l.clave, l])), [todas]);
  const seleccionadas = [...seleccion].map((c) => porClave.get(c)).filter((l): l is Linea => !!l);
  const todasVisiblesMarcadas = lineas.length > 0 && lineas.every((l) => seleccion.has(l.clave));

  const refrescar = () => queryClient.invalidateQueries({ queryKey: ['libro-caja'] });
  const errorToast = (e: unknown, defecto: string) => {
    const err = e as { response?: { data?: { error?: string } } };
    toast({ title: 'Error', description: err.response?.data?.error || defecto, variant: 'destructive' });
  };

  const abrir = (tipo: 'entrada' | 'salida', l?: Linea) => {
    setEditando({ id: l ? Number(l.ref.id) : undefined, tipo });
    setForm(l ? {
      fecha: l.fecha, monto: decimalATexto(l.entrada || l.salida), descripcion: l.descripcion,
      categoria: l.categoria ?? 'otro', comentario: l.comentario ?? '',
    } : { ...VACIO, fecha: hoyISO() });
  };

  const guardar = async () => {
    if (!editando) return;
    setGuardando(true);
    try {
      const datos = { ...form, monto: parseDecimal(form.monto), tipo: editando.tipo };
      if (editando.id) await updateMovimientoCaja(editando.id, datos);
      else await createMovimientoCaja(datos);
      refrescar();
      setEditando(null);
    } catch (e) {
      errorToast(e, 'No se pudo guardar');
    } finally {
      setGuardando(false);
    }
  };

  const comentar = async (clave: string) => {
    const texto = nuevo.trim();
    if (!texto) return;
    try {
      await createComentarioCaja(clave, texto);
      setNuevo('');
      refrescar();
    } catch (e) {
      errorToast(e, 'No se pudo guardar el comentario');
    }
  };
  const quitarComentario = async (id: number) => {
    try {
      await deleteComentarioCaja(id);
      refrescar();
    } catch (e) {
      errorToast(e, 'No se pudo eliminar el comentario');
    }
  };

  const abrirConfirmar = (l: Linea) => {
    setConfirmando(l);
    setFormCobro({ fecha: l.fecha, medio: l.medio && l.medio !== 'otro' ? l.medio : 'transferencia', receptor: l.receptor ?? 'vendedor' });
  };
  const confirmarCobro = async () => {
    if (!confirmando) return;
    setGuardando(true);
    try {
      await actualizarCobro(Number(confirmando.clave.replace('cobro-', '')), formCobro);
      refrescar();
      setConfirmando(null);
    } catch (e) {
      errorToast(e, 'No se pudo confirmar el cobro');
    } finally {
      setGuardando(false);
    }
  };

  const alternar = (clave: string) => setSeleccion((s) => {
    const n = new Set(s);
    if (n.has(clave)) n.delete(clave);
    else n.add(clave);
    return n;
  });
  const marcarVisibles = () => setSeleccion(todasVisiblesMarcadas ? new Set() : new Set(lineas.map((l) => l.clave)));

  const descartar = async () => {
    if (!descartando) return;
    setGuardando(true);
    try {
      await descartarLineasCaja(descartando, motivo.trim());
      toast({ title: descartando.length === 1 ? 'Movimiento descartado' : `${descartando.length} movimientos descartados` });
      setSeleccion(new Set());
      setDescartando(null);
      refrescar();
    } catch (e) {
      errorToast(e, 'No se pudo descartar');
    } finally {
      setGuardando(false);
    }
  };
  const restaurar = async (claves: string[]) => {
    try {
      await restaurarLineasCaja(claves);
      setSeleccion(new Set());
      refrescar();
    } catch (e) {
      errorToast(e, 'No se pudo restaurar');
    }
  };
  const guardarInicio = async (fecha: string | null) => {
    setGuardando(true);
    try {
      await setInicioLibroCaja(fecha);
      setEditInicio(null);
      refrescar();
    } catch (e) {
      errorToast(e, 'No se pudo guardar el punto de partida');
    } finally {
      setGuardando(false);
    }
  };

  if (q.isLoading) return <LoadingSpinner />;
  if (!libro) return <p className="p-6 text-center text-sm text-muted-foreground">No se pudo cargar el libro de caja.</p>;

  const monto = parseDecimal(form.monto);

  return (
    <div className="space-y-4">
      {confirmDialog}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <StatCard title="Saldo anterior" value={formatCLP(libro.saldo_anterior)} icon={Landmark} description="Antes del período" />
        <StatCard title="Entradas" value={formatCLP(libro.total_entradas)} icon={ArrowDownCircle} accent="text-green-600" />
        <StatCard title="Salidas" value={formatCLP(libro.total_salidas)} icon={ArrowUpCircle} accent="text-destructive" />
        <StatCard
          title="Saldo final"
          value={formatCLP(libro.saldo_final)}
          icon={Wallet}
          accent={libro.saldo_final < 0 ? 'text-destructive' : undefined}
        />
      </div>

      <CierreCajaPanel receptor={receptor} ultimo={libro.cierre} />

      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border bg-card px-4 py-3 text-sm">
        <div className="flex min-w-0 items-start gap-3">
          <Flag className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground" />
          {libro.inicio ? (
            <p>
              <span className="font-medium">El libro parte el {formatFecha(libro.inicio)}.</span>{' '}
              <span className="text-muted-foreground">Lo anterior no se considera.</span>
            </p>
          ) : (
            <p className="text-muted-foreground">
              El libro considera todo el historial. Define un punto de partida para ignorar lo anterior.
            </p>
          )}
        </div>
        <Button variant="ghost" size="sm" onClick={() => setEditInicio(libro.inicio ?? hoyISO())}>
          {libro.inicio ? 'Cambiar' : 'Definir punto de partida'}
        </Button>
      </div>

      {porConfirmar > 0 && filtros.estado !== 'por_confirmar' && (
        <button
          type="button"
          onClick={() => filtrar({ estado: 'por_confirmar' })}
          className="w-full rounded-lg border border-amber-500/50 bg-amber-50 px-3 py-2 text-left text-sm text-amber-800 hover:bg-amber-100 dark:bg-amber-950/30 dark:text-amber-300"
        >
          {porConfirmar === 1
            ? '1 cobro está por confirmar: se registró solo al marcar el pedido Pagado.'
            : `${porConfirmar} cobros están por confirmar: se registraron solos al marcar los pedidos Pagados.`}
          {' '}Revisa su fecha y medio de pago →
        </button>
      )}

      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-[200px] flex-1">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
            <Input
              value={filtros.texto}
              onChange={(e) => filtrar({ texto: e.target.value })}
              placeholder="Buscar cliente, factura, comentario o monto…"
              className="pl-8"
              aria-label="Buscar movimientos"
            />
          </div>
          <div className="flex gap-2">
            <Button variant="outline" onClick={() => abrir('entrada')}><Plus className="mr-1 h-4 w-4" /> Entrada</Button>
            <Button variant="outline" onClick={() => abrir('salida')}><Plus className="mr-1 h-4 w-4" /> Salida</Button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Select value={receptor} onValueChange={(v) => setReceptor(v as 'todos' | 'empresa')}>
            <SelectTrigger className="h-9 w-[190px]" aria-label="Cobros"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="todos">Cobros: todos</SelectItem>
              <SelectItem value="empresa">Cobros: cuenta empresa</SelectItem>
            </SelectContent>
          </Select>
          <Select value={filtros.tipo} onValueChange={(v) => filtrar({ tipo: v })}>
            <SelectTrigger className="h-9 w-[150px]" aria-label="Tipo"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="todos">Entradas y salidas</SelectItem>
              <SelectItem value="entradas">Solo entradas</SelectItem>
              <SelectItem value="salidas">Solo salidas</SelectItem>
            </SelectContent>
          </Select>
          <Select value={filtros.origen} onValueChange={(v) => filtrar({ origen: v, categoria: v === 'manual' ? filtros.categoria : 'todas' })}>
            <SelectTrigger className="h-9 w-[160px]" aria-label="Origen"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="todos">Todos los orígenes</SelectItem>
              <SelectItem value="pedido">Pedidos</SelectItem>
              <SelectItem value="factura">Facturas</SelectItem>
              <SelectItem value="manual">Manuales</SelectItem>
            </SelectContent>
          </Select>
          {filtros.origen === 'manual' && (
            <Select value={filtros.categoria} onValueChange={(v) => filtrar({ categoria: v })}>
              <SelectTrigger className="h-9 w-[170px]" aria-label="Categoría"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="todas">Todas las categorías</SelectItem>
                {categorias.map((c) => <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>)}
              </SelectContent>
            </Select>
          )}
          <Select value={filtros.estado} onValueChange={(v) => filtrar({ estado: v as Estado })}>
            <SelectTrigger className="h-9 w-[170px]" aria-label="Estado"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="todos">Cualquier estado</SelectItem>
              <SelectItem value="por_confirmar">Por confirmar ({porConfirmar})</SelectItem>
              <SelectItem value="con_comentarios">Con comentarios</SelectItem>
              {libro.cierre && <SelectItem value="abiertos">Después del cierre</SelectItem>}
            </SelectContent>
          </Select>
          <label className="flex items-center gap-2 px-1 text-sm text-muted-foreground">
            <Switch checked={verDescartados} onCheckedChange={setVerDescartados} />
            Ver descartados{libro.descartados > 0 && ` (${libro.descartados})`}
          </label>
          {hayFiltros && (
            <Button variant="ghost" size="sm" onClick={() => setFiltros(FILTROS_VACIOS)}>
              <X className="mr-1 h-3.5 w-3.5" /> Limpiar
            </Button>
          )}
        </div>
        {hayFiltros && (
          <p className="text-xs text-muted-foreground">
            {lineas.length} de {todas.length} movimientos · entradas {formatCLP(sumaEntradas)} · salidas {formatCLP(sumaSalidas)}
            {' '}· neto {formatCLP(sumaEntradas - sumaSalidas)}
          </p>
        )}
      </div>

      {seleccion.size > 0 && (
        <div className="sticky top-2 z-10 flex flex-wrap items-center gap-2 rounded-xl border bg-card px-4 py-2 text-sm shadow-sm">
          <span className="font-medium">{seleccion.size} seleccionado{seleccion.size === 1 ? '' : 's'}</span>
          <div className="ml-auto flex flex-wrap gap-2">
            {seleccionadas.some((l) => !l.descartado) && (
              <Button size="sm" variant="outline" onClick={() => { setMotivo(''); setDescartando(seleccionadas.filter((l) => !l.descartado).map((l) => l.clave)); }}>
                <EyeOff className="mr-1 h-4 w-4" /> Descartar
              </Button>
            )}
            {seleccionadas.some((l) => l.descartado) && (
              <Button size="sm" variant="outline" onClick={() => restaurar(seleccionadas.filter((l) => l.descartado).map((l) => l.clave))}>
                <RotateCcw className="mr-1 h-4 w-4" /> Restaurar
              </Button>
            )}
            <Button size="sm" variant="ghost" onClick={() => setSeleccion(new Set())}>Quitar selección</Button>
          </div>
        </div>
      )}

      <div className="rounded-xl border bg-card">
        {lineas.length > 0 && (
          <label className="flex items-center gap-2 border-b px-4 py-2 text-xs text-muted-foreground xl:hidden">
            <Checkbox checked={todasVisiblesMarcadas} onCheckedChange={marcarVisibles} aria-label="Seleccionar todos" />
            Seleccionar todos
          </label>
        )}
        <div className="hidden grid-cols-[6rem_1fr_7rem_7rem_8rem_auto] gap-3 border-b px-4 py-2 text-xs font-medium text-muted-foreground xl:grid">
          <span className="flex items-center gap-2">
            <Checkbox checked={todasVisiblesMarcadas} onCheckedChange={marcarVisibles} aria-label="Seleccionar todos" />
            Fecha
          </span>
          <span>Descripción</span>
          <span className="text-right">Entrada</span><span className="text-right">Salida</span>
          <span className="text-right">Saldo</span><span />
        </div>
        {lineas.length === 0 && (
          <p className="p-6 text-center text-sm text-muted-foreground">
            {hayFiltros ? 'Ningún movimiento coincide con la búsqueda.' : 'Sin movimientos en este período.'}
          </p>
        )}
        <div className="divide-y">
          {lineas.map((l) => (
            <div key={l.clave} className={cn(l.descartado && 'bg-muted/30')}>
              <div className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 px-4 py-3 xl:grid-cols-[6rem_1fr_7rem_7rem_8rem_auto]">
                <span className="flex items-center gap-1 text-xs text-muted-foreground tabular-nums xl:text-sm xl:text-foreground">
                  <Checkbox checked={seleccion.has(l.clave)} onCheckedChange={() => alternar(l.clave)}
                    aria-label={`Seleccionar ${l.descripcion}`} className="mr-1" />
                  {l.cerrado && <Lock className="h-3 w-3 text-muted-foreground" aria-label="Cerrado" />}
                  {formatFecha(l.fecha)}
                </span>
                <span className={cn('row-span-2 text-right font-semibold tabular-nums xl:hidden', l.descartado && 'opacity-50 line-through')}>
                  <span className={l.entrada > 0 ? 'text-green-600' : 'text-destructive'}>
                    {l.entrada > 0 ? '+' : '−'}{formatCLP(l.entrada || l.salida)}
                  </span>
                  {!l.descartado && <span className="block text-[11px] font-normal text-muted-foreground">saldo {formatCLP(l.saldo)}</span>}
                </span>
                <div className="min-w-0 xl:col-start-2 xl:row-start-1">
                  <p className={cn('truncate text-sm font-medium', l.descartado && 'text-muted-foreground line-through')}>{l.descripcion}</p>
                  <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
                    <Badge variant="secondary" className="text-[10px]">{ETIQUETA_ORIGEN[l.origen]}</Badge>
                    {l.descartado && (
                      <Badge variant="outline" className="text-[10px] text-muted-foreground" title={l.descarte?.usuario ? `Descartado por ${l.descarte.usuario}` : undefined}>
                        descartado{l.descarte?.motivo && `: ${l.descarte.motivo}`}
                      </Badge>
                    )}
                    {l.automatico && !l.descartado && (
                      <button type="button" onClick={() => abrirConfirmar(l)} title="Confirmar fecha y medio de pago">
                        <Badge variant="outline" className="border-amber-500 text-[10px] text-amber-600 hover:bg-amber-50">
                          por confirmar
                        </Badge>
                      </button>
                    )}
                    {l.origen === 'pedido' && !l.automatico && l.medio && (
                      <span className="text-xs text-muted-foreground">{nombreMedio(l.medio)}</span>
                    )}
                    {l.origen === 'manual' && <span className="text-xs text-muted-foreground">{nombreCategoria(l.categoria)}</span>}
                    {l.comentario && <span className="truncate text-xs text-muted-foreground">· {l.comentario}</span>}
                  </div>
                </div>
                <span className={cn('hidden text-right tabular-nums xl:block', l.entrada > 0 && 'font-medium text-green-600', l.descartado && 'opacity-50 line-through')}>
                  {l.entrada > 0 ? formatCLP(l.entrada) : ''}
                </span>
                <span className={cn('hidden text-right tabular-nums xl:block', l.salida > 0 && 'font-medium text-destructive', l.descartado && 'opacity-50 line-through')}>
                  {l.salida > 0 ? formatCLP(l.salida) : ''}
                </span>
                <span className={cn('hidden text-right font-semibold tabular-nums xl:block', l.saldo < 0 && 'text-destructive')}>
                  {l.descartado ? '' : formatCLP(l.saldo)}
                </span>
                <div className="col-span-2 flex justify-end xl:col-span-1">
                  {l.descartado ? (
                    <Button variant="ghost" size="icon" className="h-8 w-8" aria-label="Restaurar movimiento" title="Restaurar"
                      onClick={() => restaurar([l.clave])}>
                      <RotateCcw className="h-3.5 w-3.5" />
                    </Button>
                  ) : (
                    <Button variant="ghost" size="icon" className="h-8 w-8" aria-label="Descartar movimiento" title="Descartar"
                      onClick={() => { setMotivo(''); setDescartando([l.clave]); }}>
                      <EyeOff className="h-3.5 w-3.5" />
                    </Button>
                  )}
                  <Button variant="ghost" size="sm" className="h-8 gap-1 px-2 text-xs" aria-label="Comentarios"
                    aria-expanded={abierta === l.clave}
                    onClick={() => { setAbierta(abierta === l.clave ? null : l.clave); setNuevo(''); }}>
                    <MessageSquare className={cn('h-3.5 w-3.5', l.comentarios.length > 0 && 'text-primary')} />
                    {l.comentarios.length > 0 && l.comentarios.length}
                  </Button>
                  {l.editable && !l.descartado && (
                    <>
                      <Button variant="ghost" size="icon" className="h-8 w-8" aria-label="Editar movimiento"
                        onClick={() => abrir(l.entrada > 0 ? 'entrada' : 'salida', l)}>
                        <Pencil className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        variant="ghost"
                        size="icon"
                        className="h-8 w-8"
                        aria-label="Eliminar movimiento"
                        onClick={() => confirm({
                          title: '¿Eliminar este movimiento?',
                          description: `${l.descripcion} · ${formatCLP(l.entrada || l.salida)}`,
                          confirmLabel: 'Eliminar',
                          destructive: true,
                          onConfirm: async () => {
                            try {
                              await deleteMovimientoCaja(Number(l.ref.id));
                              refrescar();
                            } catch (e) {
                              errorToast(e, 'No se pudo eliminar');
                            }
                          },
                        })}
                      >
                        <Trash2 className="h-3.5 w-3.5 text-destructive" />
                      </Button>
                    </>
                  )}
                </div>
              </div>
              {abierta === l.clave && (
                <div className="space-y-2 bg-muted/40 px-4 py-3">
                  {l.comentarios.length === 0 && <p className="text-xs text-muted-foreground">Sin comentarios.</p>}
                  {l.comentarios.map((c) => (
                    <div key={c.id} className="flex items-start justify-between gap-2 text-sm">
                      <div className="min-w-0">
                        <p className="whitespace-pre-wrap break-words">{c.texto}</p>
                        <p className="text-[11px] text-muted-foreground">
                          {c.usuario && `${c.usuario} · `}{formatFecha(c.creado.slice(0, 10))}
                        </p>
                      </div>
                      <Button variant="ghost" size="icon" className="h-6 w-6 shrink-0" aria-label="Eliminar comentario"
                        onClick={() => quitarComentario(c.id)}>
                        <X className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  ))}
                  <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); comentar(l.clave); }}>
                    <Input value={nuevo} onChange={(e) => setNuevo(e.target.value)} placeholder="Agregar comentario…" maxLength={2000} />
                    <Button type="submit" size="sm" disabled={!nuevo.trim()}>Agregar</Button>
                  </form>
                </div>
              )}
            </div>
          ))}
        </div>
      </div>

      <Dialog open={!!editando} onOpenChange={(o) => !o && setEditando(null)}>
        <DialogContent className="sm:max-w-[460px]">
          <DialogHeader>
            <DialogTitle>
              {editando?.id ? 'Editar' : 'Nueva'} {editando?.tipo === 'entrada' ? 'entrada' : 'salida'} de caja
            </DialogTitle>
          </DialogHeader>
          <div className="grid gap-4">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label>Fecha</Label>
                <Input type="date" value={form.fecha} onChange={(e) => setForm({ ...form, fecha: e.target.value })} />
              </div>
              <div className="space-y-1.5">
                <Label>Monto</Label>
                <DecimalInput value={form.monto} onValueChange={(t) => setForm({ ...form, monto: t })} placeholder="$" />
              </div>
            </div>
            {libro.cierre && form.fecha && form.fecha <= libro.cierre.fecha && (
              <p className="text-sm text-destructive">La caja está cerrada hasta el {formatFecha(libro.cierre.fecha)}: usa una fecha posterior.</p>
            )}
            <div className="space-y-1.5">
              <Label>Descripción</Label>
              <Input value={form.descripcion} onChange={(e) => setForm({ ...form, descripcion: e.target.value })} placeholder="Ej: aporte de capital" />
            </div>
            <div className="space-y-1.5">
              <Label>Categoría</Label>
              <Select value={form.categoria} onValueChange={(v) => setForm({ ...form, categoria: v })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  {categorias.filter((c) => c.value !== 'ajuste').map((c) => <SelectItem key={c.value} value={c.value}>{c.label}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label>Comentario</Label>
              <Textarea rows={2} value={form.comentario} onChange={(e) => setForm({ ...form, comentario: e.target.value })} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditando(null)}>Cancelar</Button>
            <Button disabled={guardando || !form.descripcion.trim() || monto <= 0} onClick={guardar}>Guardar</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!confirmando} onOpenChange={(o) => !o && setConfirmando(null)}>
        <DialogContent className="sm:max-w-[420px]">
          <DialogHeader>
            <DialogTitle>Confirmar cobro</DialogTitle>
            <DialogDescription>
              {confirmando?.descripcion} · {formatCLP(confirmando?.entrada ?? 0)}. Se registró solo al marcar el pedido
              Pagado; indica cuándo y cómo llegó realmente la plata.
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-4">
            <div className="space-y-1.5">
              <Label>Fecha en que se recibió</Label>
              <Input type="date" value={formCobro.fecha} onChange={(e) => setFormCobro({ ...formCobro, fecha: e.target.value })} />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label>Medio de pago</Label>
                <Select value={formCobro.medio} onValueChange={(v) => setFormCobro({ ...formCobro, medio: v })}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {MEDIOS_PAGO.map((m) => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div className="space-y-1.5">
                <Label>Lo recibió</Label>
                <Select value={formCobro.receptor} onValueChange={(v) => setFormCobro({ ...formCobro, receptor: v })}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="vendedor">Vendedor</SelectItem>
                    <SelectItem value="empresa">Cuenta empresa</SelectItem>
                  </SelectContent>
                </Select>
              </div>
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirmando(null)}>Cancelar</Button>
            <Button disabled={guardando || !formCobro.fecha} onClick={confirmarCobro}>Confirmar</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!descartando} onOpenChange={(o) => !o && setDescartando(null)}>
        <DialogContent className="sm:max-w-[440px]">
          <DialogHeader>
            <DialogTitle>
              Descartar {descartando?.length === 1 ? 'movimiento' : `${descartando?.length ?? 0} movimientos`}
            </DialogTitle>
            <DialogDescription>
              {descartando?.length === 1
                ? `${porClave.get(descartando[0])?.descripcion} · ${formatCLP(descartando ? descartando.reduce((t, c) => t + (porClave.get(c)?.entrada || porClave.get(c)?.salida || 0), 0) : 0)}.`
                : `Suman ${formatCLP(descartando ? descartando.reduce((t, c) => t + (porClave.get(c)?.entrada || porClave.get(c)?.salida || 0), 0) : 0)}.`}
              {' '}Dejan de contar en el saldo del libro, pero no se borran: el pedido o la factura quedan igual y
              puedes restaurarlos cuando quieras con “Ver descartados”.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label>Motivo (opcional)</Label>
            <Input value={motivo} onChange={(e) => setMotivo(e.target.value)} maxLength={255} placeholder="Ej: llegó a otra cuenta" />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDescartando(null)}>Cancelar</Button>
            <Button disabled={guardando} onClick={descartar}>Descartar</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={editInicio !== null} onOpenChange={(o) => !o && setEditInicio(null)}>
        <DialogContent className="sm:max-w-[420px]">
          <DialogHeader>
            <DialogTitle>Punto de partida del libro</DialogTitle>
            <DialogDescription>
              Todo lo anterior a esta fecha deja de considerarse (cobros, pagos y movimientos manuales). Para partir con
              el saldo correcto, registra ese día una entrada “Saldo inicial” con lo que había en la cuenta.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label>Considerar desde</Label>
            <Input type="date" value={editInicio ?? ''} onChange={(e) => setEditInicio(e.target.value)} />
          </div>
          <DialogFooter className="gap-2 sm:justify-between">
            {libro.inicio ? (
              <Button variant="ghost" disabled={guardando} onClick={() => guardarInicio(null)}>Usar todo el historial</Button>
            ) : <span />}
            <div className="flex gap-2">
              <Button variant="outline" onClick={() => setEditInicio(null)}>Cancelar</Button>
              <Button disabled={guardando || !editInicio} onClick={() => guardarInicio(editInicio)}>Guardar</Button>
            </div>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
