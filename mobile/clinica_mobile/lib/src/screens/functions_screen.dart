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
  });
  final ClinicCompany company;
  final VoidCallback onBack;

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
      const Text(
        'Referencia del menú actual, no conectada. El acceso real dependerá de los permisos de cada usuario. Las funciones pendientes no abren la web.',
        style: TextStyle(color: ClinicColors.muted),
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
              '${group.entries.length} funciones · pendientes',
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
            const ListTile(
              title: Text(
                'VISTA PREVIA · SIN CONEXIÓN',
                style: TextStyle(fontSize: 12, fontWeight: FontWeight.w800),
              ),
              subtitle: Text(
                'Este catálogo no representa permisos concedidos a tu cuenta.',
              ),
            ),
            for (final entry in group.entries)
              ListTile(
                key: ValueKey('function-${entry.id}'),
                title: Text(entry.title),
                subtitle: const Text('Pendiente de adaptación nativa'),
                trailing: const Icon(Icons.chevron_right),
                onTap: () => Navigator.push(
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
