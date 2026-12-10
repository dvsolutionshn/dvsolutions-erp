import 'package:flutter/material.dart';

import '../models.dart';

class PatientsScreen extends StatefulWidget {
  const PatientsScreen({
    super.key,
    required this.snapshot,
    required this.onBack,
  });
  final ClinicSnapshot snapshot;
  final VoidCallback onBack;
  @override
  State<PatientsScreen> createState() => _PatientsScreenState();
}

class _PatientsScreenState extends State<PatientsScreen> {
  String _search = '';
  @override
  Widget build(BuildContext context) {
    final patients = widget.snapshot.patients
        .where(
          (patient) => '${patient.name} ${patient.code}'.toLowerCase().contains(
            _search.toLowerCase(),
          ),
        )
        .toList();
    return ListView(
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
        const SizedBox(height: 12),
        Container(
          padding: const EdgeInsets.all(22),
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(26),
            gradient: const LinearGradient(
              colors: [Color(0xFF12324A), Color(0xFF185D68)],
            ),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const Text(
                'DIRECTORIO CLÍNICO',
                style: TextStyle(
                  color: Colors.white70,
                  letterSpacing: 2,
                  fontSize: 10,
                ),
              ),
              const SizedBox(height: 8),
              const Text(
                'Pacientes',
                style: TextStyle(
                  color: Colors.white,
                  fontSize: 29,
                  fontWeight: FontWeight.w800,
                ),
              ),
              const SizedBox(height: 6),
              Text(
                widget.snapshot.company.name,
                style: const TextStyle(color: Colors.white70),
              ),
            ],
          ),
        ),
        const SizedBox(height: 16),
        OutlinedButton.icon(
          onPressed: () => _notice('Generar link de paciente nuevo'),
          icon: const Icon(Icons.link),
          label: const Text('Generar link de paciente nuevo'),
        ),
        const SizedBox(height: 12),
        TextField(
          key: const Key('patient-search'),
          onChanged: (value) => setState(() => _search = value),
          decoration: const InputDecoration(
            prefixIcon: Icon(Icons.search),
            hintText: 'Buscar paciente...',
          ),
        ),
        const SizedBox(height: 14),
        Text(
          '${patients.length} pacientes · Datos ficticios',
          style: const TextStyle(color: Color(0xFF6E8191)),
        ),
        for (final patient in patients)
          Card(
            margin: const EdgeInsets.only(top: 12),
            child: ListTile(
              contentPadding: const EdgeInsets.all(14),
              leading: CircleAvatar(
                backgroundColor: const Color(0xFFE6F6F3),
                child: Text(patient.name[0]),
              ),
              title: Text(
                patient.name,
                style: const TextStyle(fontWeight: FontWeight.w800),
              ),
              subtitle: Text(patient.code),
              trailing: const Icon(Icons.chevron_right),
              onTap: () => _showPatient(patient),
            ),
          ),
        if (patients.isEmpty)
          const Padding(
            padding: EdgeInsets.all(24),
            child: Text('No encontramos pacientes con esos datos.'),
          ),
        const SizedBox(height: 22),
        FilledButton.icon(
          onPressed: () => _notice('Crear paciente'),
          icon: const Icon(Icons.add),
          label: const Text('Crear paciente'),
        ),
      ],
    );
  }

  void _showPatient(PatientSummary patient) => showModalBottomSheet<void>(
    context: context,
    showDragHandle: true,
    builder: (context) => SafeArea(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              patient.name,
              style: const TextStyle(fontWeight: FontWeight.w800, fontSize: 22),
            ),
            Text(patient.code),
            const SizedBox(height: 16),
            const Text(
              'Ejemplo de ficha nativa. No corresponde a un paciente real.',
            ),
            const SizedBox(height: 16),
            OutlinedButton(
              onPressed: () => _notice('Editar paciente'),
              child: const Text('Editar paciente · Pendiente de conexión'),
            ),
          ],
        ),
      ),
    ),
  );

  void _notice(String title) => showDialog<void>(
    context: context,
    builder: (context) => AlertDialog(
      title: Text(title),
      content: const Text(
        'Función inventariada para la adaptación nativa. Esta vista previa no guarda pacientes ni genera enlaces reales.',
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Entendido'),
        ),
      ],
    ),
  );
}
