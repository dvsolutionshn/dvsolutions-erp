// Offline presentation fixture derived from docs/parity_inventory.json.
// NOT a permission resolver. Its historical markers are not live availability.
// Connected destinations come from current server capabilities and descriptors.
// Tests compare all entries against the audited source reference.
import 'navigation_reference.dart';

const previewNavigation = NavigationReference([
  ReferenceGroup(
    id: 'clinical',
    title: 'Clínica',
    entries: [
      ReferenceEntry('gastos_adicionales', 'Gastos Adicionales'),
      ReferenceEntry('recetas', 'Recetas'),
      ReferenceEntry('plantillas_recetas', 'Plantillas de recetas'),
      ReferenceEntry('manuales', 'Manuales PDF'),
      ReferenceEntry('anexos', 'Exámenes y anexos'),
      ReferenceEntry('expediente', 'Expediente clínico'),
      ReferenceEntry('registrar_historia', 'Registrar nota clínica'),
      ReferenceEntry('evaluaciones', 'Evaluación y tricopigmentación'),
      ReferenceEntry('antecedentes', 'Antecedentes adicionales'),
      ReferenceEntry('tratamientos', 'Tratamientos'),
      ReferenceEntry('planes_tratamiento', 'Planes por paciente'),
      ReferenceEntry('terapias', 'Terapias'),
      ReferenceEntry('registrar_terapia', 'Registrar terapia'),
      ReferenceEntry('camara', 'Cámara hiperbárica'),
      ReferenceEntry('postquirurgicas', 'Seguimiento postquirúrgico'),
      ReferenceEntry('camara_citas', 'Cámara desde citas'),
      ReferenceEntry('postquirurgicas_citas', 'Postquirúrgicas desde citas'),
    ],
  ),
  ReferenceGroup(
    id: 'operation',
    title: 'Operación',
    entries: [
      ReferenceEntry('catalogo_productos', 'Catálogo de productos'),
      ReferenceEntry('crear_producto', 'Crear producto'),
      ReferenceEntry('entradas_lotes', 'Agregar existencia por lote'),
      ReferenceEntry('traslado_avanzado', 'Traslado entre bodegas'),
      ReferenceEntry('kardex', 'Historial de inventario'),
      ReferenceEntry('transferencias', 'Transferencias rápidas'),
      ReferenceEntry('recibos', 'Recibos'),
      ReferenceEntry('cobros', 'Registrar y corregir cobros'),
      ReferenceEntry('proveedores', 'Proveedores'),
      ReferenceEntry('compras', 'Compras'),
    ],
  ),
  ReferenceGroup(
    id: 'administrative',
    title: 'Administración',
    entries: [
      ReferenceEntry(
        'catalogo_tratamientos',
        'Catálogo de tratamientos de agenda',
      ),
      ReferenceEntry('configuracion', 'Configuración clínica'),
      ReferenceEntry('usuarios', 'Usuarios y permisos'),
      ReferenceEntry('empresa', 'Configuración de empresa'),
      ReferenceEntry('configuracion_avanzada', 'Opciones avanzadas'),
      ReferenceEntry('configuracion_crm', 'Agenda y comunicación'),
    ],
  ),
]);
