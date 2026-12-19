import 'package:flutter/material.dart';

import '../models.dart';
import '../theme.dart';
import '../widgets.dart';

class PatientsScreen extends StatefulWidget {
  const PatientsScreen({
    super.key,
    required this.snapshot,
    required this.onBack,
    this.readStatus,
    this.onSearch,
    this.onOpenPatient,
    this.initialQuery = '',
    this.onCreatePatient,
    this.onGenerateRegistrationLink,
    this.onEditPatient,
    this.onOpenRecord,
    this.onOpenRecipes,
    this.onOpenDocuments,
    this.onChoosePatient,
    this.canChoosePatient,
    this.onOpenTreatments,
    this.onOpenPlans,
    this.onOpenTherapies,
    this.onOpenCamera,
    this.onOpenPostSurgical,
    this.onMoreClinical,
  });
  final ClinicSnapshot snapshot;
  final VoidCallback onBack;
  final ClinicReadStatus? readStatus;
  final ValueChanged<String>? onSearch;
  final ValueChanged<PatientSummary>? onOpenPatient;
  final String initialQuery;
  final VoidCallback? onCreatePatient;
  final VoidCallback? onGenerateRegistrationLink;
  final ValueChanged<PatientSummary>? onEditPatient;
  final ValueChanged<PatientSummary>? onOpenRecord;
  final ValueChanged<PatientSummary>? onOpenRecipes, onOpenDocuments;
  final ValueChanged<PatientSummary>? onChoosePatient;
  final ValueChanged<PatientSummary>? onMoreClinical;
  final bool Function(PatientSummary)? canChoosePatient;
  final ValueChanged<PatientSummary>? onOpenTreatments,
      onOpenPlans,
      onOpenTherapies,
      onOpenCamera,
      onOpenPostSurgical;
  @override
  State<PatientsScreen> createState() => _PatientsScreenState();
}

class _PatientsScreenState extends State<PatientsScreen> {
  late String _search;
  late final TextEditingController _searchController;
  @override
  void initState() {
    super.initState();
    _search = widget.initialQuery;
    _searchController = TextEditingController(text: _search);
  }

  @override
  void dispose() {
    _searchController.clear();
    _searchController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final preview = widget.snapshot.isPreview;
    final status = widget.readStatus;
    final patients = preview
        ? widget.snapshot.patients
              .where(
                (patient) => '${patient.name} ${patient.code ?? ''}'
                    .toLowerCase()
                    .contains(_search.toLowerCase()),
              )
              .toList()
        : widget.snapshot.patients;
    final ready = preview || status?.ready == true;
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
              colors: [ClinicColors.navy, ClinicColors.navy2],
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
        if (widget.onChoosePatient == null &&
            (preview || widget.onGenerateRegistrationLink != null)) ...[
          OutlinedButton.icon(
            key: const Key('generate-registration-link'),
            onPressed: preview
                ? () => _notice('Generar link de paciente nuevo')
                : widget.onGenerateRegistrationLink,
            icon: const Icon(Icons.link),
            label: const Text('Generar y copiar enlace'),
          ),
          const SizedBox(height: 12),
        ],
        TextField(
          key: const Key('patient-search'),
          controller: _searchController,
          maxLength: 100,
          onChanged: (value) {
            setState(() => _search = value);
            widget.onSearch?.call(value);
          },
          decoration: const InputDecoration(
            prefixIcon: Icon(Icons.search),
            hintText: 'Buscar paciente...',
            counterText: '',
          ),
        ),
        const SizedBox(height: 14),
        Text(
          preview
              ? '${patients.length} pacientes · Datos ficticios'
              : status?.ready == true
              ? '${status!.total} pacientes'
              : 'Directorio de la empresa activa',
          style: const TextStyle(color: ClinicColors.muted),
        ),
        if (status != null) ClinicReadFeedback(status: status),
        if (ready)
          for (final patient in patients)
            Card(
              key: ValueKey('patient-card-${patient.id}'),
              margin: const EdgeInsets.only(top: 12),
              child: ListTile(
                contentPadding: const EdgeInsets.all(14),
                leading: CircleAvatar(
                  backgroundColor: const Color(0xFFE6F6F3),
                  child: Text(
                    patient.name.characters.isEmpty
                        ? 'P'
                        : patient.name.characters.first,
                  ),
                ),
                title: Text(
                  patient.name,
                  style: const TextStyle(fontWeight: FontWeight.w800),
                ),
                subtitle: patient.code == null ? null : Text(patient.code!),
                trailing: widget.onChoosePatient != null
                    ? Icon(
                        widget.canChoosePatient?.call(patient) == true
                            ? Icons.chevron_right
                            : Icons.lock_outline,
                      )
                    : !preview &&
                          (widget.onMoreClinical != null ||
                              (patient.canViewRecipes &&
                                  widget.onOpenRecipes != null) ||
                              (patient.canViewDocuments &&
                                  widget.onOpenDocuments != null) ||
                              (patient.canViewTreatments &&
                                  widget.onOpenTreatments != null) ||
                              (patient.canViewPlans &&
                                  widget.onOpenPlans != null) ||
                              (patient.canViewRecord &&
                                  widget.onOpenTherapies != null) ||
                              (patient.canViewControls &&
                                  (widget.onOpenCamera != null ||
                                      widget.onOpenPostSurgical != null)))
                    ? PopupMenuButton<String>(
                        key: ValueKey('patient-clinical-actions-${patient.id}'),
                        tooltip: 'Acciones del paciente',
                        onSelected: (value) {
                          switch (value) {
                            case 'recipes':
                              widget.onOpenRecipes?.call(patient);
                            case 'documents':
                              widget.onOpenDocuments?.call(patient);
                            case 'record':
                              widget.onOpenRecord?.call(patient);
                            case 'edit':
                              widget.onEditPatient?.call(patient);
                            case 'treatments':
                              widget.onOpenTreatments?.call(patient);
                            case 'plans':
                              widget.onOpenPlans?.call(patient);
                            case 'therapies':
                              widget.onOpenTherapies?.call(patient);
                            case 'camera':
                              widget.onOpenCamera?.call(patient);
                            case 'post':
                              widget.onOpenPostSurgical?.call(patient);
                            case 'more':
                              widget.onMoreClinical?.call(patient);
                          }
                        },
                        itemBuilder: (context) => [
                          if (widget.onMoreClinical != null)
                            const PopupMenuItem(
                              value: 'more',
                              child: Text('Más opciones clínicas'),
                            ),
                          if (patient.canViewTreatments &&
                              widget.onOpenTreatments != null)
                            const PopupMenuItem(
                              value: 'treatments',
                              child: Text('Tratamientos'),
                            ),
                          if (patient.canViewPlans &&
                              widget.onOpenPlans != null)
                            const PopupMenuItem(
                              value: 'plans',
                              child: Text('Planes por paciente'),
                            ),
                          if (patient.canViewRecord &&
                              widget.onOpenTherapies != null)
                            const PopupMenuItem(
                              value: 'therapies',
                              child: Text('Terapias'),
                            ),
                          if (patient.canViewControls &&
                              widget.onOpenCamera != null)
                            const PopupMenuItem(
                              value: 'camera',
                              child: Text('Cámara hiperbárica'),
                            ),
                          if (patient.canViewControls &&
                              widget.onOpenPostSurgical != null)
                            const PopupMenuItem(
                              value: 'post',
                              child: Text('Seguimiento postquirúrgico'),
                            ),
                          if (patient.canViewRecipes &&
                              widget.onOpenRecipes != null)
                            const PopupMenuItem(
                              value: 'recipes',
                              child: Text('Recetas'),
                            ),
                          if (patient.canViewDocuments &&
                              widget.onOpenDocuments != null)
                            const PopupMenuItem(
                              value: 'documents',
                              child: Text('Exámenes y documentos'),
                            ),
                          if (patient.canViewRecord &&
                              widget.onOpenRecord != null)
                            const PopupMenuItem(
                              value: 'record',
                              child: Text('Expediente clínico'),
                            ),
                          if (patient.canEdit && widget.onEditPatient != null)
                            const PopupMenuItem(
                              value: 'edit',
                              child: Text('Editar paciente'),
                            ),
                        ],
                      )
                    : Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          if (!preview &&
                              patient.canViewRecord &&
                              widget.onOpenRecord != null)
                            IconButton(
                              key: ValueKey(
                                'open-patient-record-${patient.id}',
                              ),
                              tooltip: 'Ver expediente clínico',
                              onPressed: () => widget.onOpenRecord!(patient),
                              icon: const Icon(Icons.folder_shared_outlined),
                            ),
                          if (!preview &&
                              patient.canEdit &&
                              widget.onEditPatient != null)
                            IconButton(
                              key: ValueKey('edit-patient-row-${patient.id}'),
                              tooltip: 'Editar paciente',
                              onPressed: () => widget.onEditPatient!(patient),
                              icon: const Icon(Icons.edit_outlined),
                            ),
                          if (patient.canViewDetail &&
                              (preview || widget.onOpenPatient != null))
                            const Icon(Icons.chevron_right),
                        ],
                      ),
                onTap: widget.onChoosePatient != null
                    ? widget.canChoosePatient?.call(patient) == true
                          ? () => widget.onChoosePatient!(patient)
                          : null
                    : patient.canViewDetail &&
                          (preview || widget.onOpenPatient != null)
                    ? () => _open(patient)
                    : !preview &&
                          patient.canViewRecord &&
                          widget.onOpenRecord != null
                    ? () => widget.onOpenRecord!(patient)
                    : null,
              ),
            ),
        if (ready && patients.isEmpty)
          const Padding(
            padding: EdgeInsets.all(24),
            child: Text('No encontramos pacientes con esos datos.'),
          ),
        if (status != null) ClinicReadPager(status: status),
        const SizedBox(height: 22),
        if (preview || widget.onCreatePatient != null)
          FilledButton.icon(
            onPressed: preview
                ? () => _notice('Crear paciente')
                : widget.onCreatePatient,
            icon: const Icon(Icons.add),
            label: const Text('Crear paciente'),
          ),
      ],
    );
  }

  void _open(PatientSummary patient) {
    if (!widget.snapshot.isPreview) {
      widget.onOpenPatient?.call(patient);
      return;
    }
    showModalBottomSheet<void>(
      context: context,
      showDragHandle: true,
      builder: (context) => SafeArea(
        child: SingleChildScrollView(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Text(
                patient.name,
                style: const TextStyle(
                  fontWeight: FontWeight.w800,
                  fontSize: 22,
                ),
              ),
              if (patient.code != null) Text(patient.code!),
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
  }

  void _notice(String title) => showClinicPreview(
    context,
    title: title,
    isPreview: widget.snapshot.isPreview,
  );
}
