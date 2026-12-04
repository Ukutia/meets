import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { CalendarCheck } from 'lucide-react';
import { declararCompras, getComprasMes, getFacturas } from '@/services/api';
import { usePeriodo } from '@/contexts/PeriodoContext';
import { formatCLP, formatFecha } from '@/lib/utils';
import { ETIQUETA_DECLARACION, mesSiguiente, nombreMes, type EstadoDeclaracion } from '@/lib/cierre';
import { totalAPagar } from '@/types';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { LoadingSpinner } from '@/components/shared/LoadingSpinner';
import { ErrorMessage } from '@/components/shared/ErrorMessage';
import { useConfirm } from '@/components/shared/ConfirmDialog';
import { useToast } from '@/hooks/use-toast';
import { Etiqueta } from '@/components/cierre/DetallePedidoCierre';

type Num = string | number;
interface DeclaracionCompra { estado: EstadoDeclaracion | 'excluida'; mes: string; arrastrado: boolean; editable: boolean }
interface GastoCierre { id: number; fecha: string; descripcion: string; proveedor: string; numero_documento: string; total: Num; iva: Num; declaracion: DeclaracionCompra }
interface CierreCompras { facturas: { numero_factura: string; iva: Num; declaracion: DeclaracionCompra }[]; gastos: GastoCierre[] }

// Una fila por factura de compra o gasto con factura; la clave distingue ambos ('f:100', 'g:7').
interface Fila {
  clave: string; tipo: 'factura' | 'gasto'; numero: string; fecha: string; proveedor: string; detalle?: string;
  total: number; iva: number; notas: number | null; saldo: number | null; enlace: string; d: DeclaracionCompra;
}

export function ComprasMes({ mes }: { mes: string }) {
  const { seleccionado: periodo } = usePeriodo();
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const { confirm, dialog } = useConfirm();
  const [busqueda, setBusqueda] = useState('');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const ultimoMarcado = useRef<string | null>(null);
  const mayus = useRef(false);

  const facturasQ = useQuery({ queryKey: ['facturas'], queryFn: async () => (await getFacturas()).data });
  const cierreQ = useQuery({
    queryKey: ['cierre-compras', mes, periodo?.id],
    queryFn: async () => (await getComprasMes({ mes, periodo: periodo?.id })).data as CierreCompras,
  });

  const todas = useMemo<Fila[]>(() => {
    const porNumero = new Map((facturasQ.data ?? []).map((f) => [f.numero_factura, f]));
    const facturas = (cierreQ.data?.facturas ?? []).flatMap((c): Fila[] => {
      const f = porNumero.get(c.numero_factura);
      if (!f) return [];
      return [{
        clave: `f:${f.numero_factura}`, tipo: 'factura', numero: f.numero_factura, fecha: f.fecha,
        proveedor: f.proveedor_nombre ?? 'Sin proveedor', total: Number(f.total), iva: Number(c.iva),
        notas: Number(f.total_notas_credito ?? 0), saldo: Math.max(totalAPagar(f) - Number(f.pago_factura?.monto_del_pago ?? 0), 0),
        enlace: `/facturas?buscar=${encodeURIComponent(f.numero_factura)}`, d: c.declaracion,
      }];
    });
    const gastos = (cierreQ.data?.gastos ?? []).map((g): Fila => ({
      clave: `g:${g.id}`, tipo: 'gasto', numero: g.numero_documento || '—', fecha: g.fecha,
      proveedor: g.proveedor || 'Sin proveedor', detalle: g.descripcion, total: Number(g.total), iva: Number(g.iva),
      notas: null, saldo: null, enlace: '/gastos', d: g.declaracion,
    }));
    return [...facturas, ...gastos].sort((a, b) => b.fecha.localeCompare(a.fecha));
  }, [facturasQ.data, cierreQ.data]);

  // Al cambiar de mes o recargar, lo ya declarado queda marcado.
  const declaradasKey = todas.filter((x) => x.d.estado === 'declarado').map((x) => x.clave).join('|');
  useEffect(() => { setSelectedIds(declaradasKey ? declaradasKey.split('|') : []); ultimoMarcado.current = null; }, [declaradasKey, mes, periodo?.id]);

  const declararMutation = useMutation({
    mutationFn: (claves: string[]) => declararCompras({
      mes, periodo: periodo?.id,
      facturas: claves.filter((c) => c.startsWith('f:')).map((c) => c.slice(2)),
      gastos: claves.filter((c) => c.startsWith('g:')).map((c) => Number(c.slice(2))),
    }),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ['cierre-compras'] });
      queryClient.invalidateQueries({ queryKey: ['conciliacion'] });
      toast({ title: `${r.data.declaradas} documento(s) declarados en ${nombreMes(mes)}`,
        description: r.data.diferidas ? `${r.data.diferidas} pasan a ${nombreMes(r.data.mes_siguiente)}.` : undefined });
    },
    onError: (e: { response?: { data?: { error?: string } } }) => toast({ title: 'Error', description: e?.response?.data?.error || 'No se pudo guardar', variant: 'destructive' }),
  });

  if (facturasQ.isLoading || cierreQ.isLoading) return <LoadingSpinner />;
  if (facturasQ.error || cierreQ.error) return <ErrorMessage message="No se pudieron cargar las compras del mes" />;

  const q = busqueda.trim().toLowerCase();
  const filas = todas.filter((x) => `${x.numero} ${x.proveedor} ${x.detalle ?? ''}`.toLowerCase().includes(q));
  const editables = filas.filter((x) => x.d.editable);
  const marcadas = todas.filter((x) => x.d.editable && selectedIds.includes(x.clave));
  const visiblesMarcadas = editables.filter((x) => selectedIds.includes(x.clave)).length;
  const ivaMarcado = marcadas.reduce((s, x) => s + x.iva, 0);
  const cuentan = filas.filter((x) => x.d.estado === 'pendiente' || x.d.estado === 'declarado');
  const compras = cuentan.reduce((s, x) => s + x.total, 0);
  const iva = cuentan.reduce((s, x) => s + x.iva, 0);
  const pendiente = cuentan.reduce((s, x) => s + (x.saldo ?? 0), 0);
  const diferidas = filas.filter((x) => x.d.estado === 'diferido').length;

  // Con Mayús se marca (o desmarca) todo el tramo entre el último documento tocado y este.
  const toggle = (clave: string, conMayus: boolean) => {
    const marcar = !selectedIds.includes(clave);
    const desde = ultimoMarcado.current === null ? -1 : editables.findIndex((x) => x.clave === ultimoMarcado.current);
    const hasta = editables.findIndex((x) => x.clave === clave);
    ultimoMarcado.current = clave;
    if (conMayus && desde >= 0 && hasta >= 0) {
      const tramo = editables.slice(Math.min(desde, hasta), Math.max(desde, hasta) + 1).map((x) => x.clave);
      setSelectedIds((ids) => marcar ? [...new Set([...ids, ...tramo])] : ids.filter((i) => !tramo.includes(i)));
      return;
    }
    setSelectedIds((ids) => marcar ? [...ids, clave] : ids.filter((i) => i !== clave));
  };
  const toggleVisibles = (marcar: boolean) => {
    const visibles = editables.map((x) => x.clave);
    setSelectedIds((ids) => marcar ? [...new Set([...ids, ...visibles])] : ids.filter((i) => !visibles.includes(i)));
  };

  const declarar = () => {
    const quedan = todas.filter((x) => x.d.editable).length - marcadas.length;
    confirm({
      title: `Cerrar declaración de compras de ${nombreMes(mes)}`,
      description: `Se declaran ${marcadas.length} documento(s), IVA ${formatCLP(ivaMarcado)}. `
        + (quedan ? `Los otros ${quedan} pasan a ${nombreMes(mesSiguiente(mes))}.` : 'No queda ninguno para el mes siguiente.'),
      confirmLabel: 'Cerrar declaración',
      onConfirm: () => declararMutation.mutate(marcadas.map((x) => x.clave)),
    });
  };

  return <div className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="font-semibold">Compras y gastos con factura del mes</h2>
        <p className="text-sm text-muted-foreground">Marca lo que declaraste en {nombreMes(mes)} y cierra la declaración: lo no marcado pasa a {nombreMes(mesSiguiente(mes))}. Con Mayús + clic marcas un tramo.</p></div>
      <div className="flex gap-2">
        <Button variant="outline" asChild><Link to="/facturas">Administrar facturas</Link></Button>
        <Button onClick={declarar} disabled={declararMutation.isPending || !editables.length}><CalendarCheck className="h-4 w-4 mr-2" />Cerrar declaración</Button>
      </div>
    </div>
    <div className="grid gap-3 sm:grid-cols-3">
      {[['Compras y gastos con IVA', compras], ['IVA crédito', iva], ['Saldo por pagar de las facturas', pendiente]].map(([label, valor]) => <div key={String(label)} className="rounded-lg border bg-card p-4"><p className="text-sm text-muted-foreground">{label}</p><p className="text-xl font-semibold tabular-nums">{formatCLP(Number(valor))}</p></div>)}
    </div>
    <Input aria-label="Buscar compra o gasto" placeholder="Buscar por folio, proveedor o descripción…" value={busqueda} onChange={e => setBusqueda(e.target.value)} className="max-w-sm" />
    <div className="rounded-lg border bg-card"><Table><TableHeader><TableRow>
      <TableHead className="w-12"><Checkbox aria-label="Seleccionar todos los documentos visibles" disabled={!editables.length}
        checked={editables.length > 0 && visiblesMarcadas === editables.length ? true : visiblesMarcadas > 0 ? 'indeterminate' : false}
        onCheckedChange={(c) => toggleVisibles(c === true)} /></TableHead>
      <TableHead>Documento</TableHead><TableHead>Fecha</TableHead><TableHead>Proveedor</TableHead><TableHead className="text-right">Total con IVA</TableHead><TableHead className="text-right">IVA</TableHead><TableHead className="text-right">Notas de crédito</TableHead><TableHead className="text-right">Saldo por pagar</TableHead></TableRow></TableHeader><TableBody>
      {filas.map((x) => <TableRow key={x.clave} className={x.d.editable ? undefined : 'opacity-60'} data-state={x.d.editable && selectedIds.includes(x.clave) ? 'selected' : undefined}>
        <TableCell onClickCapture={(e) => { mayus.current = e.shiftKey; }}>
          <Checkbox aria-label={`Declarar ${x.tipo} ${x.numero}`} disabled={!x.d.editable}
            checked={x.d.editable && selectedIds.includes(x.clave)} onCheckedChange={() => toggle(x.clave, mayus.current)} />
        </TableCell>
        <TableCell className="font-medium">
          {x.tipo === 'gasto' && <span className="text-xs text-muted-foreground mr-1">Gasto</span>}
          <Link className="underline underline-offset-4" to={x.enlace}>{x.numero}</Link>
          {x.detalle && <span className="block text-xs font-normal text-muted-foreground">{x.detalle}</span>}
          <span className="block">{x.d.estado === 'excluida'
            ? <Etiqueta texto="Excluida del F29" clase="bg-muted text-muted-foreground" />
            : <Etiqueta {...ETIQUETA_DECLARACION[x.d.estado]} texto={x.d.estado === 'diferido' ? `Pasa a ${nombreMes(x.d.mes)}`
              : x.d.arrastrado ? `${ETIQUETA_DECLARACION[x.d.estado].texto} · de ${nombreMes(x.fecha.slice(0, 7))}` : ETIQUETA_DECLARACION[x.d.estado].texto} />}</span></TableCell>
        <TableCell>{formatFecha(x.fecha)}</TableCell><TableCell>{x.proveedor}</TableCell>
        <TableCell className="text-right tabular-nums">{formatCLP(x.total)}</TableCell>
        <TableCell className="text-right tabular-nums">{formatCLP(x.iva)}</TableCell>
        <TableCell className="text-right tabular-nums">{x.notas === null ? '—' : formatCLP(x.notas)}</TableCell>
        <TableCell className="text-right tabular-nums">{x.saldo === null ? '—' : formatCLP(x.saldo)}</TableCell></TableRow>)}
      {!filas.length && <TableRow><TableCell colSpan={8} className="h-24 text-center text-muted-foreground">{busqueda ? 'No hay documentos que coincidan con la búsqueda.' : 'No hay facturas de compra ni gastos con factura en este mes y período.'}</TableCell></TableRow>}
    </TableBody></Table></div>
    <p className="text-xs text-muted-foreground">{cuentan.length} documentos en {nombreMes(mes)}{diferidas > 0 && ` · ${diferidas} pasaron a ${nombreMes(mesSiguiente(mes))} o después`}. Los gastos sin factura no van al F29. La comparación con el SII está en Revisión tributaria.</p>
    {dialog}
  </div>;
}
