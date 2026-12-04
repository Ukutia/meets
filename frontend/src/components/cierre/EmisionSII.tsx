import { useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CheckCircle2, CircleAlert, FileUp } from 'lucide-react';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { useToast } from '@/hooks/use-toast';
import { getCAFs, getEmisorSII, guardarEmisorSII, subirCAF } from '@/services/api';
import { formatFecha } from '@/lib/utils';

interface Emisor {
  rut_empresa: string; razon_social: string; giro: string; direccion: string; comuna: string;
  sii_fecha_resolucion: string | null; sii_numero_resolucion: number;
}
interface EstadoEmision {
  emisor: Emisor; ambiente: string; transporte: string; proveedor: string; folios_disponibles: number;
  url_verificacion: string; requisitos: { clave: string; ok: boolean; detalle: string }[];
}
interface CAFFila {
  id: number; tipo: number; tipo_nombre: string; ambiente: string; desde: number; hasta: number;
  siguiente: number; disponibles: number; fecha_autorizacion: string;
}

const CAMPOS: { k: keyof Emisor; label: string; tipo?: string; ancho?: boolean }[] = [
  { k: 'rut_empresa', label: 'RUT empresa' },
  { k: 'razon_social', label: 'Razón social', ancho: true },
  { k: 'giro', label: 'Giro', ancho: true },
  { k: 'direccion', label: 'Dirección' },
  { k: 'comuna', label: 'Comuna' },
  { k: 'sii_fecha_resolucion', label: 'Fecha resolución SII', tipo: 'date' },
  { k: 'sii_numero_resolucion', label: 'N° resolución (0 en certificación)', tipo: 'number' },
];

/** Emisión directa al SII: qué falta para emitir, datos del emisor y folios (CAF). */
export function EmisionSII() {
  const queryClient = useQueryClient();
  const { toast } = useToast();
  const archivo = useRef<HTMLInputElement>(null);
  const [form, setForm] = useState<Emisor | null>(null);

  const { data } = useQuery({ queryKey: ['emisor-sii'], queryFn: async () => (await getEmisorSII()).data as EstadoEmision });
  const { data: cafs = [] } = useQuery({ queryKey: ['caf-sii'], queryFn: async () => (await getCAFs()).data as CAFFila[] });
  useEffect(() => { if (data && !form) setForm(data.emisor); }, [data, form]);

  const error = (e: any) => toast({ title: 'Error', description: e?.response?.data?.error || 'No se pudo guardar', variant: 'destructive' });
  const guardar = useMutation({
    mutationFn: () => guardarEmisorSII(form as unknown as Record<string, unknown>),
    onSuccess: (r) => { queryClient.setQueryData(['emisor-sii'], r.data); setForm(r.data.emisor); toast({ title: 'Datos del emisor guardados' }); },
    onError: error,
  });
  const subir = useMutation({
    mutationFn: (file: File) => { const fd = new FormData(); fd.append('archivo', file); return subirCAF(fd); },
    onSuccess: (r) => {
      queryClient.invalidateQueries({ queryKey: ['caf-sii'] });
      queryClient.invalidateQueries({ queryKey: ['emisor-sii'] });
      toast({ title: `CAF cargado: folios ${r.data.desde} a ${r.data.hasta}` });
    },
    onError: error,
    onSettled: () => { if (archivo.current) archivo.current.value = ''; },
  });

  if (!data || !form) return null;
  const listo = data.requisitos.every((r) => r.ok || r.clave === 'xsd');

  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">Emisión de boletas directo al SII</CardTitle>
        <CardDescription>
          Ambiente: <strong>{data.ambiente === 'produccion' ? 'producción' : 'certificación (sin validez tributaria)'}</strong>
          {' · '}envío {data.transporte.toUpperCase()}{data.proveedor === 'openfactura' && ' · hoy se emite por OpenFactura (SII_EMISION)'}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <ul className="space-y-1.5 text-sm">
          {data.requisitos.map((r) => (
            <li key={r.clave} className="flex items-start gap-2">
              {r.ok ? <CheckCircle2 className="h-4 w-4 mt-0.5 text-emerald-600 shrink-0" />
                : <CircleAlert className="h-4 w-4 mt-0.5 text-amber-600 shrink-0" />}
              <span className={r.ok ? 'text-muted-foreground' : ''}>{r.detalle}</span>
            </li>
          ))}
        </ul>
        <p className="text-xs text-muted-foreground">
          {listo ? 'Lista para emitir.' : 'Faltan requisitos: la emisión fallará hasta completarlos.'}
          {' '}Sitio de verificación impreso en cada boleta: <span className="font-mono">{data.url_verificacion}</span>
        </p>

        <form className="grid grid-cols-2 gap-3" onSubmit={(e) => { e.preventDefault(); guardar.mutate(); }}>
          {CAMPOS.map(({ k, label, tipo, ancho }) => (
            <div key={k} className={`space-y-1 ${ancho ? 'col-span-2' : ''}`}>
              <Label className="text-xs" htmlFor={`emisor-${k}`}>{label}</Label>
              <Input id={`emisor-${k}`} type={tipo ?? 'text'} value={(form[k] ?? '') as string | number}
                onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
            </div>
          ))}
          <div className="col-span-2">
            <Button type="submit" size="sm" disabled={guardar.isPending}>{guardar.isPending ? 'Guardando...' : 'Guardar datos del emisor'}</Button>
          </div>
        </form>

        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <p className="text-sm font-medium">Folios (CAF) · {data.folios_disponibles} boletas disponibles</p>
            <input ref={archivo} type="file" accept=".xml,text/xml" className="hidden"
              onChange={(e) => e.target.files?.[0] && subir.mutate(e.target.files[0])} />
            <Button size="sm" variant="outline" disabled={subir.isPending} onClick={() => archivo.current?.click()}>
              <FileUp className="h-4 w-4 mr-1" />{subir.isPending ? 'Subiendo...' : 'Subir CAF del SII'}
            </Button>
          </div>
          {cafs.length > 0 && (
            <Table>
              <TableHeader><TableRow>
                <TableHead>Tipo</TableHead><TableHead>Ambiente</TableHead><TableHead>Rango</TableHead>
                <TableHead>Siguiente</TableHead><TableHead className="text-right">Quedan</TableHead><TableHead>Autorizado</TableHead>
              </TableRow></TableHeader>
              <TableBody>
                {cafs.map((c) => (
                  <TableRow key={c.id}>
                    <TableCell>{c.tipo_nombre}</TableCell><TableCell>{c.ambiente}</TableCell>
                    <TableCell>{c.desde}–{c.hasta}</TableCell><TableCell>{c.siguiente}</TableCell>
                    <TableCell className="text-right">{c.disponibles}</TableCell><TableCell>{formatFecha(c.fecha_autorizacion)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
