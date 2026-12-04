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

interface DeclaracionCompra { estado: EstadoDeclaracion | 'excluida'; mes: string; arrastrado: boolean; editable: boolean }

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
    queryFn: async () => (await getComprasMes({ mes, periodo: periodo?.id })).data as {
      facturas: { numero_factura: string; iva: string; declaracion: DeclaracionCompra }[];
    },
  });

  // Al cambiar de mes o recargar, lo ya declarado queda marcado.
  const declaradasKey = (cierreQ.data?.facturas ?? []).filter((f) => f.declaracion.estado === 'declarado').map((f) => f.numero_factura).join('|');
  useEffect(() => { setSelectedIds(declaradasKey ? declaradasKey.split('|') : []); ultimoMarcado.current = null; }, [declaradasKey, mes, periodo?.id]);

  const declararMutation = useMutation({
    mutationFn: (ids: string[]) => declararCompras({ mes, facturas: ids, periodo: periodo?.id }),
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ['cierre-compras'] });
      queryClient.invalidateQueries({ queryKey: ['conciliacion'] });
      toast({ title: `${r.data.declaradas} factura(s) declaradas en ${nombreMes(mes)}`,
        description: r.data.diferidas ? `${r.data.diferidas} pasan a ${nombreMes(r.data.mes_siguiente)}.` : undefined });
    },
    onError: (e: { response?: { data?: { error?: string } } }) => toast({ title: 'Error', description: e?.response?.data?.error || 'No se pudo guardar', variant: 'destructive' }),
  });

  const filas = useMemo(() => {
    const porNumero = new Map((facturasQ.data ?? []).map((f) => [f.numero_factura, f]));
    const q = busqueda.trim().toLowerCase();
    return (cierreQ.data?.facturas ?? []).flatMap((c) => {
      const f = porNumero.get(c.numero_factura);
      return f && `${f.numero_factura} ${f.proveedor_nombre ?? ''}`.toLowerCase().includes(q) ? [{ f, d: c.declaracion }] : [];
    }).sort((a, b) => b.f.fecha.localeCompare(a.f.fecha));
  }, [facturasQ.data, cierreQ.data, busqueda]);

  if (facturasQ.isLoading || cierreQ.isLoading) return <LoadingSpinner />;
  if (facturasQ.error || cierreQ.error) return <ErrorMessage message="No se pudieron cargar las facturas de compra" />;

  const editables = filas.filter((x) => x.d.editable);
  const marcadas = (cierreQ.data?.facturas ?? []).filter((c) => c.declaracion.editable && selectedIds.includes(c.numero_factura));
  const visiblesMarcadas = editables.filter((x) => selectedIds.includes(x.f.numero_factura)).length;
  const ivaMarcado = marcadas.reduce((s, c) => s + Number(c.iva), 0);
  const cuentan = filas.filter((x) => x.d.estado === 'pendiente' || x.d.estado === 'declarado');
  const compras = cuentan.reduce((s, x) => s + Number(x.f.total), 0);
  const notas = cuentan.reduce((s, x) => s + Number(x.f.total_notas_credito ?? 0), 0);
  const pendiente = cuentan.reduce((s, x) => s + Math.max(totalAPagar(x.f) - Number(x.f.pago_factura?.monto_del_pago ?? 0), 0), 0);
  const diferidas = filas.filter((x) => x.d.estado === 'diferido').length;

  // Con Mayús se marca (o desmarca) todo el tramo entre la última factura tocada y esta.
  const toggle = (id: string, conMayus: boolean) => {
    const marcar = !selectedIds.includes(id);
    const desde = ultimoMarcado.current === null ? -1 : editables.findIndex((x) => x.f.numero_factura === ultimoMarcado.current);
    const hasta = editables.findIndex((x) => x.f.numero_factura === id);
    ultimoMarcado.current = id;
    if (conMayus && desde >= 0 && hasta >= 0) {
      const tramo = editables.slice(Math.min(desde, hasta), Math.max(desde, hasta) + 1).map((x) => x.f.numero_factura);
      setSelectedIds((ids) => marcar ? [...new Set([...ids, ...tramo])] : ids.filter((i) => !tramo.includes(i)));
      return;
    }
    setSelectedIds((ids) => marcar ? [...ids, id] : ids.filter((i) => i !== id));
  };
  const toggleVisibles = (marcar: boolean) => {
    const visibles = editables.map((x) => x.f.numero_factura);
    setSelectedIds((ids) => marcar ? [...new Set([...ids, ...visibles])] : ids.filter((i) => !visibles.includes(i)));
  };

  const declarar = () => {
    const quedan = (cierreQ.data?.facturas ?? []).filter((c) => c.declaracion.editable).length - marcadas.length;
    confirm({
      title: `Cerrar declaración de compras de ${nombreMes(mes)}`,
      description: `Se declaran ${marcadas.length} factura(s), IVA ${formatCLP(ivaMarcado)}. `
        + (quedan ? `Las otras ${quedan} pasan a ${nombreMes(mesSiguiente(mes))}.` : 'No queda ninguna para el mes siguiente.'),
      confirmLabel: 'Cerrar declaración',
      onConfirm: () => declararMutation.mutate(marcadas.map((c) => c.numero_factura)),
    });
  };

  return <div className="space-y-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 className="font-semibold">Facturas de compra del mes</h2>
        <p className="text-sm text-muted-foreground">Marca las facturas que declaraste en {nombreMes(mes)} y cierra la declaración: las no marcadas pasan a {nombreMes(mesSiguiente(mes))}. Con Mayús + clic marcas un tramo.</p></div>
      <div className="flex gap-2">
        <Button variant="outline" asChild><Link to="/facturas">Administrar facturas</Link></Button>
        <Button onClick={declarar} disabled={declararMutation.isPending || !editables.length}><CalendarCheck className="h-4 w-4 mr-2" />Cerrar declaración</Button>
      </div>
    </div>
    <div className="grid gap-3 sm:grid-cols-3">
      {[['Compras con IVA', compras], ['Notas de crédito de estas facturas', notas], ['Saldo por pagar de estas facturas', pendiente]].map(([label, valor]) => <div key={String(label)} className="rounded-lg border bg-card p-4"><p className="text-sm text-muted-foreground">{label}</p><p className="text-xl font-semibold tabular-nums">{formatCLP(Number(valor))}</p></div>)}
    </div>
    <Input aria-label="Buscar factura de compra" placeholder="Buscar por folio o proveedor…" value={busqueda} onChange={e => setBusqueda(e.target.value)} className="max-w-sm" />
    <div className="rounded-lg border bg-card"><Table><TableHeader><TableRow>
      <TableHead className="w-12"><Checkbox aria-label="Seleccionar todas las facturas visibles" disabled={!editables.length}
        checked={editables.length > 0 && visiblesMarcadas === editables.length ? true : visiblesMarcadas > 0 ? 'indeterminate' : false}
        onCheckedChange={(c) => toggleVisibles(c === true)} /></TableHead>
      <TableHead>Factura</TableHead><TableHead>Fecha</TableHead><TableHead>Proveedor</TableHead><TableHead className="text-right">Total con IVA</TableHead><TableHead className="text-right">Notas de crédito</TableHead><TableHead className="text-right">Saldo por pagar</TableHead></TableRow></TableHeader><TableBody>
      {filas.map(({ f, d }) => <TableRow key={f.numero_factura} className={d.editable ? undefined : 'opacity-60'} data-state={d.editable && selectedIds.includes(f.numero_factura) ? 'selected' : undefined}>
        <TableCell onClickCapture={(e) => { mayus.current = e.shiftKey; }}>
          <Checkbox aria-label={`Declarar factura ${f.numero_factura}`} disabled={!d.editable}
            checked={d.editable && selectedIds.includes(f.numero_factura)} onCheckedChange={() => toggle(f.numero_factura, mayus.current)} />
        </TableCell>
        <TableCell className="font-medium"><Link className="underline underline-offset-4" to={`/facturas?buscar=${encodeURIComponent(f.numero_factura)}`}>{f.numero_factura}</Link>
          <span className="block">{d.estado === 'excluida'
            ? <Etiqueta texto="Excluida del F29" clase="bg-muted text-muted-foreground" />
            : <Etiqueta {...ETIQUETA_DECLARACION[d.estado]} texto={d.estado === 'diferido' ? `Pasa a ${nombreMes(d.mes)}`
              : d.arrastrado ? `${ETIQUETA_DECLARACION[d.estado].texto} · de ${nombreMes(f.fecha.slice(0, 7))}` : ETIQUETA_DECLARACION[d.estado].texto} />}</span></TableCell>
        <TableCell>{formatFecha(f.fecha)}</TableCell><TableCell>{f.proveedor_nombre ?? 'Sin proveedor'}</TableCell><TableCell className="text-right tabular-nums">{formatCLP(f.total)}</TableCell><TableCell className="text-right tabular-nums">{formatCLP(f.total_notas_credito ?? 0)}</TableCell><TableCell className="text-right tabular-nums">{formatCLP(Math.max(totalAPagar(f) - Number(f.pago_factura?.monto_del_pago ?? 0), 0))}</TableCell></TableRow>)}
      {!filas.length && <TableRow><TableCell colSpan={7} className="h-24 text-center text-muted-foreground">{busqueda ? 'No hay facturas que coincidan con la búsqueda.' : 'No hay facturas de compra en este mes y período. Revisa el selector de mes o administra tus facturas.'}</TableCell></TableRow>}
    </TableBody></Table></div>
    <p className="text-xs text-muted-foreground">{cuentan.length} facturas en {nombreMes(mes)}{diferidas > 0 && ` · ${diferidas} pasaron a ${nombreMes(mesSiguiente(mes))} o después`}. Los saldos incluyen los pagos y notas de crédito registrados hasta ahora. La comparación con el SII está en Revisión tributaria.</p>
    {dialog}
  </div>;
}
