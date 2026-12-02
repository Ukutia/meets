import { Camera, X } from 'lucide-react';
import { cn } from '@/lib/utils';

export interface FotoMiniatura {
  key: string | number;
  src: string;
}

/** Miniaturas de las fotos de respaldo (la pesa) con botón para agregar y quitar. */
export function FotosPesa({
  fotos,
  onAgregar,
  onEliminar,
  ocupado = false,
}: {
  fotos: FotoMiniatura[];
  onAgregar: (archivos: File[]) => void;
  onEliminar: (key: FotoMiniatura['key']) => void;
  ocupado?: boolean;
}) {
  return (
    <div className="space-y-2">
      <p className="text-sm font-medium">Fotos de la pesa (respaldo)</p>
      <div className="flex flex-wrap gap-2">
        {fotos.map((f) => (
          <div key={f.key} className="relative h-20 w-20 overflow-hidden rounded-lg border bg-muted">
            <a href={f.src} target="_blank" rel="noreferrer">
              <img src={f.src} alt="Foto de la pesa" className="h-full w-full object-cover" />
            </a>
            <button
              type="button"
              aria-label="Quitar foto"
              className="absolute right-0.5 top-0.5 rounded-full bg-black/60 p-1 text-white"
              disabled={ocupado}
              onClick={() => onEliminar(f.key)}
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
        <label
          className={cn(
            'flex h-20 w-20 cursor-pointer flex-col items-center justify-center gap-1 rounded-lg border border-dashed text-muted-foreground hover:bg-muted',
            ocupado && 'pointer-events-none opacity-50',
          )}
        >
          <Camera className="h-5 w-5" />
          <span className="text-[11px] font-semibold">{ocupado ? 'Subiendo…' : 'Agregar foto'}</span>
          <input
            type="file"
            accept="image/*"
            multiple
            className="hidden"
            onChange={(e) => {
              const archivos = Array.from(e.target.files ?? []);
              e.target.value = '';
              if (archivos.length) onAgregar(archivos);
            }}
          />
        </label>
      </div>
    </div>
  );
}
