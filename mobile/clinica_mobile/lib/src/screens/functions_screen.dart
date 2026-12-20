import 'package:flutter/material.dart';

import '../models.dart';
import '../navigation_reference.dart';
import '../preview_navigation.dart';
import '../theme.dart';
import 'pending_screen.dart';

class FunctionsScreen extends StatefulWidget {
  const FunctionsScreen({
    super.key,
    required this.company,
    required this.onBack,
    this.connected = false,
    this.activeActions = const {},
  });
  final ClinicCompany company;
  final VoidCallback onBack;
  final bool connected;
  final Map<String, VoidCallback> activeActions;

  @override
  State<FunctionsScreen> createState() => _FunctionsScreenState();
}

class _FunctionsScreenState extends State<FunctionsScreen> {
  final NavigationReference _reference = previewNavigation;

  @override
  Widget build(BuildContext context) => ListView(
    padding: const EdgeInsets.all(16),
    children: [
      Align(
        alignment: Alignment.centerLeft,
        child: TextButton.icon(
          onPressed: widget.onBack,
          icon: const Icon(Icons.arrow_back),
          label: const Text('Volver al panel'),
        ),
      ),
      const Text(
        'TU APP CLÍNICA',
        style: TextStyle(
          color: Color(0xFF159C91),
          letterSpacing: 2,
          fontSize: 11,
          fontWeight: FontWeight.w800,
        ),
      ),
      const Text(
        'Más funciones',
        style: TextStyle(fontSize: 29, fontWeight: FontWeight.w800),
      ),
      const SizedBox(height: 8),
      Text('Empresa activa · ${widget.company.name}'),
      const SizedBox(height: 8),
      Text(
        widget.connected
            ? 'Las opciones disponibles respetan tus permisos. Los demás módulos mantienen su adaptación nativa pendiente.'
            : 'Referencia del menú actual, no conectada. El acceso real dependerá de los permisos de cada usuario. Las funciones pendientes no abren la web.',
        style: const TextStyle(color: ClinicColors.muted),
      ),
      const SizedBox(height: 22),
      LayoutBuilder(
        builder: (context, constraints) => Wrap(
          spacing: 12,
          runSpacing: 12,
          children: [
            for (final group in _reference.groups)
              SizedBox(
                width: (constraints.maxWidth - 12) / 2,
                child: _category(context, group),
              ),
          ],
        ),
      ),
    ],
  );

  Widget _category(BuildContext context, ReferenceGroup group) => Card(
    key: ValueKey('function-group-${group.id}'),
    clipBehavior: Clip.antiAlias,
    child: InkWell(
      onTap: () => _openGroup(context, group),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 26),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              group.id == 'clinical'
                  ? Icons.medical_services_outlined
                  : group.id == 'operation'
                  ? Icons.inventory_2_outlined
                  : Icons.tune,
              color: ClinicColors.navy2,
              size: 37,
            ),
            const SizedBox(height: 12),
            Text(
              group.title,
              textAlign: TextAlign.center,
              style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 17),
            ),
            const SizedBox(height: 7),
            Text(
              widget.connected
                  ? '${group.entries.where((entry) => widget.activeActions.containsKey(entry.id)).length} disponibles'
                  : '${group.entries.length} funciones · pendientes',
              textAlign: TextAlign.center,
              style: const TextStyle(color: ClinicColors.muted, fontSize: 11),
            ),
          ],
        ),
      ),
    ),
  );

  void _openGroup(BuildContext context, ReferenceGroup group) => Navigator.push(
    context,
    MaterialPageRoute<void>(
      builder: (context) => Scaffold(
        appBar: AppBar(title: Text(group.title)),
        body: ListView(
          children: [
            ListTile(
              title: Text(
                widget.connected
                    ? 'FUNCIONES DE ESTA EMPRESA'
                    : 'VISTA PREVIA · SIN CONEXIÓN',
                style: const TextStyle(
                  fontSize: 12,
                  fontWeight: FontWeight.w800,
                ),
              ),
              subtitle: Text(
                widget.connected
                    ? 'Los accesos disponibles conservan las autorizaciones del sistema.'
                    : 'Este catálogo no representa permisos concedidos a tu cuenta.',
              ),
            ),
            for (final entry in group.entries)
              ListTile(
                key: ValueKey('function-${entry.id}'),
                title: Text(entry.title),
                subtitle: Text(
                  widget.activeActions.containsKey(entry.id)
                      ? 'Disponible según permisos'
                      : widget.connected && _connectedEntries.contains(entry.id)
                      ? 'No disponible para tu usuario'
                      : 'Pendiente de adaptación nativa',
                ),
                trailing: const Icon(Icons.chevron_right),
                onTap: widget.connected && _connectedEntries.contains(entry.id)
                    ? widget.activeActions[entry.id]
                    : widget.activeActions[entry.id] ??
                          () => Navigator.push(
                            context,
                            MaterialPageRoute<void>(
                              builder: (context) => Scaffold(
                                body: SafeArea(
                                  child: PendingNativeScreen(
                                    title: entry.title,
                                    onBack: () => Navigator.pop(context),
                                  ),
                                ),
                              ),
                            ),
                          ),
              ),
          ],
        ),
      ),
    ),
  );
}

const _connectedEntries = {
  'camara_citas',
  'postquirurgicas_citas',
  'plantillas_recetas',
  'cobros',
  'proveedores',
  'compras',
  'recibos',
  'configuracion',
  'usuarios',
  'empresa',
  'catalogo_tratamientos',
  'configuracion_avanzada',
  'configuracion_crm',
  'antecedentes',
  'evaluaciones',
  'gastos_adicionales',
  'catalogo_productos',
  'crear_producto',
  'entradas_lotes',
  'traslado_avanzado',
  'transferencias',
  'kardex',
  'recetas',
  'anexos',
  'manuales',
  'expediente',
  'registrar_historia',
  'tratamientos',
  'planes_tratamiento',
  'terapias',
  'registrar_terapia',
  'camara',
  'postquirurgicas',
};
