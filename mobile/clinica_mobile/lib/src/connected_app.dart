import 'dart:async';

import 'package:flutter/material.dart';

import 'clinical_api.dart';
import 'clinical_state.dart';
import 'clinical_form_models.dart';
import 'clinical_save_warning.dart';
import 'models.dart';
import 'screens/agenda_screen.dart';
import 'screens/clinical_login_screen.dart';
import 'screens/clinical_form_screen.dart';
import 'screens/clinical_record_screen.dart';
import 'screens/clinical_documents_screen.dart';
import 'screens/clinical_delivery_composer_screen.dart';
import 'screens/home_screen.dart';
import 'screens/patients_screen.dart';
import 'screens/functions_screen.dart';
import 'screens/clinical_workflows_screen.dart';
import 'screens/clinical_controls_screen.dart';
import 'screens/clinical_appointment_control_screen.dart';
import 'screens/clinical_registration_screen.dart';
import 'screens/clinical_products_screen.dart';
import 'screens/clinical_product_history_screen.dart';
import 'clinical_workspace_models.dart';
import 'clinical_photo_models.dart';
import 'screens/clinical_photos_screen.dart';
import 'screens/clinical_invoices_screen.dart';
import 'clinical_record_state.dart';
import 'screens/clinical_workspace_screen.dart';
import 'clinical_administrative_review.dart';
import 'theme.dart';
import 'widgets.dart';

/// No patient data lives in routes, restoration state or persistent storage.
class ClinicalConnectedEntry extends StatefulWidget {
  const ClinicalConnectedEntry({super.key, required this.session});
  final ClinicalSessionController session;

  @override
  State<ClinicalConnectedEntry> createState() => _ClinicalConnectedEntryState();
}

class _ClinicalConnectedEntryState extends State<ClinicalConnectedEntry>
    with WidgetsBindingObserver {
  late int _generation;
  OverlayEntry? _nativeFileCover;

  @override
  void initState() {
    super.initState();
    _generation = widget.session.generation;
    widget.session.addListener(_sessionChanged);
    WidgetsBinding.instance.addObserver(this);
  }

  void _sessionChanged() {
    if (widget.session.nativeFileCovered && _nativeFileCover == null) {
      _nativeFileCover = OverlayEntry(
        builder: (context) => const Positioned.fill(
          child: BlockSemantics(
            child: Material(
              key: Key('native-file-privacy-cover'),
              color: ClinicColors.background,
              child: AbsorbPointer(
                child: Center(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      Icon(Icons.lock_outline, size: 38),
                      SizedBox(height: 16),
                      Text('Verificando acceso al archivo…'),
                      SizedBox(height: 16),
                      CircularProgressIndicator(),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      );
      Navigator.of(context).overlay?.insert(_nativeFileCover!);
    } else if (!widget.session.nativeFileCovered && _nativeFileCover != null) {
      _nativeFileCover!.remove();
      _nativeFileCover!.dispose();
      _nativeFileCover = null;
    }
    if (_generation == widget.session.generation) return;
    _generation = widget.session.generation;
    // Details also hide synchronously through their own session listener.
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (mounted) Navigator.of(context).popUntil((route) => route.isFirst);
    });
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.inactive ||
        state == AppLifecycleState.paused ||
        state == AppLifecycleState.hidden ||
        state == AppLifecycleState.detached) {
      widget.session.coverNativeFileInteraction();
    } else if (state == AppLifecycleState.resumed && widget.session.suspended) {
      unawaited(widget.session.refreshAuthorization());
    }
  }

  @override
  void dispose() {
    _nativeFileCover?.remove();
    _nativeFileCover?.dispose();
    _nativeFileCover = null;
    WidgetsBinding.instance.removeObserver(this);
    widget.session.removeListener(_sessionChanged);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: widget.session,
    builder: (context, _) {
      final session = widget.session;
      if (session.suspended || session.nativeFileCovered) {
        return const Scaffold(
          body: SafeArea(
            child: Center(
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Icon(Icons.lock_outline, size: 38),
                  SizedBox(height: 16),
                  Text('Verificando acceso…'),
                  SizedBox(height: 16),
                  CircularProgressIndicator(),
                ],
              ),
            ),
          ),
        );
      }
      if (session.ready) {
        return ClinicalReadShell(
          key: ValueKey(session.generation),
          session: session,
        );
      }
      return session.saveWarning == null
          ? ClinicalLoginScreen(session: session)
          : Scaffold(
              body: SafeArea(
                child: Column(
                  children: [
                    ClinicalSaveWarningBanner(session: session),
                    Expanded(child: ClinicalLoginScreen(session: session)),
                  ],
                ),
              ),
            );
    },
  );
}

class ClinicalReadShell extends StatefulWidget {
  const ClinicalReadShell({super.key, required this.session});
  final ClinicalSessionController session;
  @override
  State<ClinicalReadShell> createState() => _ClinicalReadShellState();
}

class _ClinicalReadShellState extends State<ClinicalReadShell> {
  late final ClinicalReadController<PatientSummary> _patients;
  late final ClinicalReadController<AppointmentSummary> _agenda;
  late final ClinicalScopedRead<List<ClinicalWorkspaceModule>> _workspace;
  ClinicSection _section = ClinicSection.home;
  late DateTime _date;
  late String _agendaView;
  bool _openingLinkedControl = false;
  bool _openingAppointmentAction = false;
  bool _openingRegistrationLink = false;
  bool _invoiceOpened = false;
  ClinicalSessionController get _session => widget.session;
  bool get _canProducts =>
      _session.bootstrap != null &&
      [
        'products_read',
        'inventory_read',
        'inventory_history_read',
        'product_create',
        'stock_lot_create',
        'stock_entry',
        'stock_transfer',
        'stock_adjust',
      ].any(_session.bootstrap!.capabilities.allows);

  @override
  void initState() {
    super.initState();
    _date = _session.selectedDate;
    _agendaView = _session.selectedAgendaView;
    _section = _session.selectedSection;
    final capabilities = _session.bootstrap!.capabilities;
    if ((_section == ClinicSection.patients &&
            !capabilities.patientsList &&
            !capabilities.allows('patient_registration_link')) ||
        (_section == ClinicSection.agenda && !capabilities.agendaRead) ||
        (_section == ClinicSection.quickInvoice &&
            !capabilities.allows('invoice_create')) ||
        (_section == ClinicSection.invoices &&
            !capabilities.allows('invoices_read'))) {
      _section = ClinicSection.home;
    }
    if (_section == ClinicSection.inventory && !_canProducts) {
      _section = ClinicSection.home;
    }
    _invoiceOpened = _section == ClinicSection.quickInvoice;
    _patients = ClinicalReadController(
      _session,
      (query, date, period, page) =>
          _session.api.patients(query: query, page: page),
    );
    _agenda = ClinicalReadController(
      _session,
      (query, date, period, page) => _session.api.agenda(
        date: date,
        view: _agendaView,
        query: query,
        period: period,
        page: page,
      ),
      sourceScoped: true,
    );
    _agenda.date = clinicDate(_date);
    _workspace = ClinicalScopedRead(
      _session,
      () => _session.api.workspaceCatalog(),
    );
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_session.ready) return;
      if (_session.bootstrap!.capabilities.patientsList) _patients.refresh();
      if (_session.bootstrap!.capabilities.agendaRead) _agenda.refresh();
      if (_session.bootstrap!.capabilities.authorizationFlags.entries.any(
        (entry) => entry.key.startsWith('workspace_') && entry.value,
      )) {
        unawaited(_workspace.load());
      }
    });
  }

  @override
  void dispose() {
    _patients.dispose();
    _agenda.dispose();
    _workspace.dispose();
    super.dispose();
  }

  void _open(ClinicSection section) {
    if (!mounted || !_session.ready) return;
    final caps = _session.bootstrap?.capabilities;
    if ((section == ClinicSection.quickInvoice &&
            caps?.allows('invoice_create') != true) ||
        (section == ClinicSection.invoices &&
            caps?.allows('invoices_read') != true)) {
      return;
    }
    if (section != _section) FocusScope.of(context).unfocus();
    if (section == ClinicSection.quickInvoice) _invoiceOpened = true;
    _session.selectedSection = section;
    setState(() => _section = section);
  }

  Future<void> _company() async {
    final selected = await showModalBottomSheet<ClinicCompany>(
      context: context,
      showDragHandle: true,
      builder: (context) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: [
            const Padding(
              padding: EdgeInsets.all(18),
              child: Text(
                'Cambiar empresa requiere iniciar sesión de nuevo.',
                style: TextStyle(fontWeight: FontWeight.w700),
              ),
            ),
            for (final company in _session.bootstrap!.companies)
              ListTile(
                title: Text(company.name),
                leading: CircleAvatar(child: Text(company.initial)),
                onTap: () => Navigator.pop(context, company),
              ),
          ],
        ),
      ),
    );
    if (mounted &&
        selected != null &&
        selected.slug != _session.bootstrap?.company.slug) {
      _session.changeCompany(selected);
    }
  }

  ClinicReadStatus _status<T>(ClinicalReadController<T> controller) =>
      ClinicReadStatus(
        loading: controller.loading,
        error: controller.failure?.message,
        page: controller.data?.page,
        total: controller.data?.total,
        onRetry: controller.refresh,
        onPrevious: controller.data != null && controller.data!.page > 1
            ? controller.previousPage
            : null,
        onNext: controller.data?.nextPage == null ? null : controller.nextPage,
      );

  Future<void> _patient(PatientSummary patient) {
    if (!_session.bootstrap!.capabilities.patientDetail ||
        !patient.canViewDetail) {
      return Future<void>.value();
    }
    final id = patient.id;
    return _showScopedDetail<Map<String, dynamic>>(
      context,
      session: _session,
      load: () => _session.api.patientDetail(id),
      builder: (context, values) => _PatientDetails(
        values: values,
        onPhotos:
            values['photos'] is ClinicalPhotoDescriptor &&
                canOpenClinicalPhotos(
                  _session,
                  values['photos'] as ClinicalPhotoDescriptor,
                )
            ? () {
                final descriptor = values['photos'] as ClinicalPhotoDescriptor;
                Navigator.pop(context);
                unawaited(
                  showClinicalPhotos(
                    this.context,
                    session: _session,
                    descriptor: descriptor,
                    onSaved: _patients.refresh,
                  ),
                );
              }
            : null,
        onMoreClinical: _patientModules.isEmpty
            ? null
            : () {
                Navigator.pop(context);
                unawaited(_patientWorkspace(id));
              },
        onTreatments:
            values['can_view_treatments'] == true &&
                _canWork(ClinicalPatientWorkArea.treatments)
            ? () {
                Navigator.pop(context);
                unawaited(
                  _workflow(ClinicalPatientWorkArea.treatments, patientId: id),
                );
              }
            : null,
        onPlans:
            values['can_view_plans'] == true &&
                _canWork(ClinicalPatientWorkArea.plans)
            ? () {
                Navigator.pop(context);
                unawaited(
                  _workflow(ClinicalPatientWorkArea.plans, patientId: id),
                );
              }
            : null,
        onTherapies:
            values['can_view_record'] == true &&
                _canWork(ClinicalPatientWorkArea.therapies)
            ? () {
                Navigator.pop(context);
                unawaited(
                  _workflow(ClinicalPatientWorkArea.therapies, patientId: id),
                );
              }
            : null,
        onCamera:
            values['can_view_controls'] == true &&
                _canWork(ClinicalPatientWorkArea.camera)
            ? () {
                Navigator.pop(context);
                unawaited(
                  _workflow(ClinicalPatientWorkArea.camera, patientId: id),
                );
              }
            : null,
        onPostSurgical:
            values['can_view_controls'] == true &&
                _canWork(ClinicalPatientWorkArea.postSurgical)
            ? () {
                Navigator.pop(context);
                unawaited(
                  _workflow(
                    ClinicalPatientWorkArea.postSurgical,
                    patientId: id,
                  ),
                );
              }
            : null,
        onRecipes:
            values['can_view_recipes'] == true &&
                (_session.bootstrap!.capabilities.recipesRead ||
                    _session.bootstrap!.capabilities.recipeCreate)
            ? () {
                Navigator.pop(context);
                unawaited(
                  showClinicalDocuments(
                    this.context,
                    session: _session,
                    patientId: id,
                    section: ClinicalDocumentsSection.recipes,
                  ),
                );
              }
            : null,
        onDocuments:
            values['can_view_documents'] == true &&
                (_session.bootstrap!.capabilities.documentsRead ||
                    _session.bootstrap!.capabilities.documentCreate)
            ? () {
                Navigator.pop(context);
                unawaited(
                  showClinicalDocuments(
                    this.context,
                    session: _session,
                    patientId: id,
                    section: ClinicalDocumentsSection.documents,
                  ),
                );
              }
            : null,
        onRecord:
            values['can_view_record'] == true &&
                _session.bootstrap!.capabilities.clinicalRecordRead
            ? () {
                Navigator.pop(context);
                unawaited(
                  showClinicalRecord(context, session: _session, patientId: id),
                );
              }
            : null,
        onEdit:
            values['can_edit'] == true &&
                _session.bootstrap!.capabilities.patientEdit
            ? () {
                Navigator.pop(context);
                unawaited(_edit(ClinicalFormResource.patient, id: id));
              }
            : null,
      ),
    );
  }

  List<ClinicalWorkspaceModule> get _patientModules =>
      _workspace.data
          ?.where(
            (item) =>
                item.kind == 'patient' &&
                _session.bootstrap!.capabilities.allows(
                  'workspace_${item.family}_${item.feature}',
                ),
          )
          .toList() ??
      const [];
  Future<void> _patientWorkspace(String id) async {
    if (!_session.ready || _patientModules.isEmpty) return;
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      useSafeArea: true,
      showDragHandle: true,
      builder: (context) => FractionallySizedBox(
        heightFactor: .85,
        child: ListView(
          padding: const EdgeInsets.all(18),
          children: [
            const Text(
              'Más opciones clínicas',
              style: TextStyle(fontSize: 24, fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 12),
            for (final module in _patientModules)
              Padding(
                padding: const EdgeInsets.only(bottom: 10),
                child: ClinicCard(
                  child: ListTile(
                    title: Text(module.title),
                    trailing: const Icon(Icons.chevron_right),
                    onTap: () => showClinicalWorkspace(
                      context,
                      session: _session,
                      module: module,
                      patientId: id,
                      onSaved: () => unawaited(_workspace.load()),
                    ),
                  ),
                ),
              ),
          ],
        ),
      ),
    );
  }

  Future<void> _appointment(AppointmentSummary appointment) {
    // Modal retry closures retain only the identifier, never the list record.
    final id = appointment.id;
    return _showScopedDetail<AppointmentSummary>(
      context,
      session: _session,
      sourceScoped: true,
      load: () => _session.api.appointmentDetail(id),
      builder: (context, item) => ClinicAppointmentDetails(
        appointment: item,
        isPreview: false,
        onPhotos:
            item.photos != null && canOpenClinicalPhotos(_session, item.photos!)
            ? () {
                final descriptor = item.photos!;
                Navigator.pop(context);
                unawaited(
                  showClinicalPhotos(
                    this.context,
                    session: _session,
                    descriptor: descriptor,
                    onSaved: _agenda.refresh,
                  ),
                );
              }
            : null,
        editableLinkedKinds: {
          for (final descriptor in item.linkedControls)
            if (canEditClinicalLinkedControl(_session, descriptor))
              descriptor.scope.kind,
        },
        onEditLinkedControl: (descriptor) {
          Navigator.pop(context);
          unawaited(_linkedControl(descriptor));
        },
        onControlAction: (action) {
          Navigator.pop(context);
          unawaited(_appointmentControl(action));
        },
        executableActions: {
          for (final action in item.actions)
            if (_canAppointmentAction(action)) action.scope.action,
        },
        onAction: (action) {
          Navigator.pop(context);
          unawaited(_appointmentAction(action));
        },
        onEdit: item.canEdit && _session.bootstrap!.capabilities.agendaEdit
            ? () {
                Navigator.pop(context);
                unawaited(_edit(ClinicalFormResource.appointment, id: id));
              }
            : null,
      ),
    );
  }

  Future<void> _linkedControl(
    ClinicalLinkedControlDescriptor descriptor,
  ) async {
    if (!mounted ||
        _openingLinkedControl ||
        !canEditClinicalLinkedControl(_session, descriptor)) {
      return;
    }
    _openingLinkedControl = true;
    final generation = _session.generation, source = _session.sourceGeneration;
    try {
      await showClinicalLinkedControlForm(
        context,
        session: _session,
        descriptor: descriptor,
      );
      if (mounted &&
          _session.ready &&
          generation == _session.generation &&
          source == _session.sourceGeneration) {
        _agenda.refresh();
      }
    } finally {
      _openingLinkedControl = false;
    }
  }

  Future<void> _appointmentControl(
    ClinicalAppointmentControlAction action,
  ) async {
    if (!mounted ||
        !_session.ready ||
        _openingLinkedControl ||
        (!action.canCreate && !action.canRead)) {
      return;
    }
    _openingLinkedControl = true;
    final generation = _session.generation, source = _session.sourceGeneration;
    try {
      if (!action.canRead && action.canCreate) {
        await showClinicalForm(
          context,
          session: _session,
          resource: ClinicalFormResource.linkedControlCreate,
          id: action.scope.appointmentId,
          linkedCreateScope: action.scope,
          sourceCompanyName: action.sourceName,
        );
      } else {
        await showAppointmentControl(
          context,
          session: _session,
          action: action,
        );
      }
      if (mounted &&
          _session.ready &&
          generation == _session.generation &&
          source == _session.sourceGeneration) {
        _agenda.refresh();
      }
    } finally {
      _openingLinkedControl = false;
    }
  }

  bool _canAppointmentAction(ClinicalAppointmentAction action) {
    if (!_session.ready || !action.canExecute) return false;
    final caps = _session.bootstrap!.capabilities;
    return action.scope.action == 'marks'
        ? caps.allows('agenda_mark_paid') || caps.allows('agenda_mark_courtesy')
        : caps.allows('agenda_${action.scope.action}');
  }

  Future<void> _appointmentAction(ClinicalAppointmentAction action) async {
    if (!mounted ||
        _openingAppointmentAction ||
        !_canAppointmentAction(action)) {
      return;
    }
    if (_session.saveWarning?.resource ==
        ClinicalFormResource.appointmentAction) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Primero revisá el guardado anterior.')),
      );
      return;
    }
    _openingAppointmentAction = true;
    final generation = _session.generation, source = _session.sourceGeneration;
    try {
      await showClinicalForm(
        context,
        session: _session,
        resource: ClinicalFormResource.appointmentAction,
        id: action.scope.appointmentId,
        appointmentScope: action.scope,
        sourceCompanyName: clinicCompanies
            .firstWhere(
              (company) => company.slug == action.scope.sourceCompanySlug,
            )
            .name,
      );
      if (mounted &&
          _session.ready &&
          generation == _session.generation &&
          source == _session.sourceGeneration) {
        _agenda.refresh();
      }
    } finally {
      _openingAppointmentAction = false;
    }
  }

  Future<void> _registrationLink() async {
    if (!mounted ||
        _openingRegistrationLink ||
        !_session.ready ||
        !_session.bootstrap!.capabilities.allows('patient_registration_link')) {
      return;
    }
    _openingRegistrationLink = true;
    try {
      await showClinicalRegistrationLink(context, session: _session);
    } finally {
      _openingRegistrationLink = false;
    }
  }

  Future<void> _newProduct() async {
    if (!_session.ready ||
        !_session.bootstrap!.capabilities.allows('product_create')) {
      return;
    }
    if (_session.saveWarning?.resource == ClinicalFormResource.product) return;
    await showClinicalForm(
      context,
      session: _session,
      resource: ClinicalFormResource.product,
    );
  }

  VoidCallback? _reviewSaveWarning() {
    final warning = _session.saveWarning,
        caps = _session.bootstrap!.capabilities;
    if (warning == null ||
        warning.companySlug != _session.bootstrap!.company.slug ||
        warning.resource == ClinicalFormResource.clinicalDelivery ||
        warning.resource == ClinicalFormResource.registrationLink ||
        warning.resource == ClinicalFormResource.workspace) {
      return null;
    }
    if (warning.resource == ClinicalFormResource.invoiceAction) {
      return caps.allows('invoices_read')
          ? () => _open(ClinicSection.invoices)
          : null;
    }
    if (warning.resource == ClinicalFormResource.linkedControlCreate) {
      return const [
            'camara_hiperbarica',
            'terapias_postquirurgicas',
          ].any((kind) => caps.allows('linked_control_read_$kind'))
          ? () => _open(ClinicSection.functions)
          : null;
    }
    if (warning.resource == ClinicalFormResource.appointmentAuxiliary) {
      return caps.patientsList ? () => _open(ClinicSection.patients) : null;
    }
    if ({
      ClinicalFormResource.product,
      ClinicalFormResource.stockOperation,
    }.contains(warning.resource)) {
      return [
            'products_read',
            'inventory_read',
            'inventory_history_read',
          ].any(caps.allows)
          ? () => _open(ClinicSection.inventory)
          : null;
    }
    final agenda = {
      ClinicalFormResource.appointment,
      ClinicalFormResource.appointmentAction,
      ClinicalFormResource.linkedControlSession,
    }.contains(warning.resource);
    if (agenda ? !caps.agendaRead : !caps.patientsList) return null;
    return () => _open(agenda ? ClinicSection.agenda : ClinicSection.patients);
  }

  Future<void> _chooseDocuments(ClinicalDocumentsSection section) async {
    if (!mounted || !_session.ready) return;
    final scope = _session.generation;
    final id = await chooseClinicalDocumentPatient(
      context,
      session: _session,
      section: section,
    );
    if (!mounted ||
        !_session.ready ||
        scope != _session.generation ||
        id == null) {
      return;
    }
    await showClinicalDocuments(
      context,
      session: _session,
      patientId: id,
      section: section,
    );
  }

  bool _canWork(ClinicalPatientWorkArea area) {
    final caps = _session.bootstrap?.capabilities;
    if (caps == null) return false;
    return switch (area) {
      ClinicalPatientWorkArea.treatments =>
        caps.allows('treatments_read') || caps.allows('treatment_create'),
      ClinicalPatientWorkArea.plans =>
        caps.allows('plans_read') || caps.allows('plan_create'),
      ClinicalPatientWorkArea.therapies =>
        caps.allows('therapies_read') || caps.allows('therapy_note_create'),
      ClinicalPatientWorkArea.registerTherapy => caps.allows(
        'therapy_note_create',
      ),
      ClinicalPatientWorkArea.camera =>
        caps.allows('controls_read_camara_hiperbarica') ||
            caps.allows('control_write_camara_hiperbarica'),
      ClinicalPatientWorkArea.postSurgical =>
        caps.allows('controls_read_terapias_postquirurgicas') ||
            caps.allows('control_write_terapias_postquirurgicas'),
    };
  }

  Future<void> _workflow(
    ClinicalPatientWorkArea area, {
    String? patientId,
  }) async {
    if (!mounted || !_session.ready || !_canWork(area)) return;
    final generation = _session.generation;
    if (area == ClinicalPatientWorkArea.treatments) {
      await showClinicalTreatments(
        context,
        session: _session,
        patientId: patientId,
      );
      return;
    }
    if (patientId == null) {
      if (!_session.bootstrap!.capabilities.patientsList) return;
      patientId = await chooseClinicalWorkflowPatient(
        context,
        session: _session,
        area: area,
      );
    }
    if (!mounted ||
        !_session.ready ||
        generation != _session.generation ||
        patientId == null) {
      return;
    }
    switch (area) {
      case ClinicalPatientWorkArea.plans:
        await showClinicalTreatments(
          context,
          session: _session,
          patientId: patientId,
          plans: true,
        );
      case ClinicalPatientWorkArea.therapies ||
          ClinicalPatientWorkArea.registerTherapy:
        await showClinicalRecord(
          context,
          session: _session,
          patientId: patientId,
          initialArea: 'terapias',
          createInitially: area == ClinicalPatientWorkArea.registerTherapy,
        );
      case ClinicalPatientWorkArea.camera ||
          ClinicalPatientWorkArea.postSurgical:
        await showClinicalControls(
          context,
          session: _session,
          patientId: patientId,
          kind: area == ClinicalPatientWorkArea.camera
              ? 'camara_hiperbarica'
              : 'terapias_postquirurgicas',
        );
      case ClinicalPatientWorkArea.treatments:
        break;
    }
  }

  Future<void> _edit(ClinicalFormResource resource, {String? id}) async {
    if (id == null && _session.saveWarning?.resource == resource) {
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Primero revisá el guardado anterior'),
          content: const Text(
            'Un guardado quedó sin confirmar. Consultá la lista y reconocé el aviso antes de crear otro registro para evitar duplicados.',
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context),
              child: const Text('Entendido'),
            ),
          ],
        ),
      );
      return;
    }
    final scope = _session.generation, sourceScope = _session.sourceGeneration;
    final result = await showClinicalForm(
      context,
      session: _session,
      resource: resource,
      id: id,
    );
    if (!mounted ||
        !_session.ready ||
        scope != _session.generation ||
        (resource == ClinicalFormResource.appointment &&
            sourceScope != _session.sourceGeneration)) {
      return;
    }
    if (result != null) {
      if (_session.bootstrap!.capabilities.patientsList) _patients.refresh();
      if (_session.bootstrap!.capabilities.agendaRead) _agenda.refresh();
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Guardado correctamente.')),
        );
      }
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_patients, _agenda, _workspace]),
    builder: (context, _) {
      final bootstrap = _session.bootstrap!;
      final capabilities = bootstrap.capabilities;
      final snapshot = ClinicSnapshot(
        company: bootstrap.company,
        date: _date,
        userName: bootstrap.userName,
        isPreview: false,
        patients: _patients.data?.items ?? const [],
        appointments: _agenda.data?.items ?? const [],
        patientTotal: _patients.query.isEmpty ? _patients.data?.total : null,
        appointmentTotal: _agenda.query.isEmpty && _agenda.period == 'all'
            ? _agenda.data?.total
            : null,
        productTotal: null,
        invoiceTotal: null,
      );
      final screen = switch (_section) {
        ClinicSection.home => HomeScreen(
          snapshot: snapshot,
          onOpen: _open,
          onCompanyTap: _company,
          showPatients: capabilities.patientsList,
          showRegistrationEntry: capabilities.allows(
            'patient_registration_link',
          ),
          showAgenda: capabilities.agendaRead,
          showQuickInvoice: capabilities.allows('invoice_create'),
          showInvoices: capabilities.allows('invoices_read'),
          showProducts: _canProducts,
          productsDescription: capabilities.allows('inventory_read')
              ? 'Consultar existencias, bodegas, lotes y próximos vencimientos.'
              : capabilities.allows('products_read')
              ? 'Consultar el catálogo de productos con tus permisos actuales.'
              : 'Usar las operaciones de inventario autorizadas, sin consultar datos no permitidos.',
          productsBadge: capabilities.allows('inventory_read')
              ? 'Ver inventario'
              : capabilities.allows('products_read')
              ? 'Ver catálogo'
              : 'Gestionar productos',
        ),
        ClinicSection.inventory when _canProducts => ClinicalProductsScreen(
          session: _session,
          onBack: () => _open(ClinicSection.home),
        ),
        ClinicSection.quickInvoice when capabilities.allows('invoice_create') =>
          const SizedBox.shrink(),
        ClinicSection.invoices when capabilities.allows('invoices_read') =>
          ClinicalInvoicesScreen(
            session: _session,
            onBack: () => _open(ClinicSection.home),
          ),
        ClinicSection.patients when capabilities.patientsList => PatientsScreen(
          snapshot: snapshot,
          onBack: () => _open(ClinicSection.home),
          onMoreClinical: _patientModules.isEmpty
              ? null
              : (patient) => unawaited(_patientWorkspace(patient.id)),
          readStatus: _status(_patients),
          initialQuery: _patients.query,
          onGenerateRegistrationLink:
              capabilities.allows('patient_registration_link')
              ? () => unawaited(_registrationLink())
              : null,
          onSearch: _patients.search,
          onOpenPatient: capabilities.patientDetail ? _patient : null,
          onCreatePatient: capabilities.patientCreate
              ? () => _edit(ClinicalFormResource.patient)
              : null,
          onEditPatient: capabilities.patientEdit
              ? (patient) => _edit(ClinicalFormResource.patient, id: patient.id)
              : null,
          onOpenRecord: capabilities.clinicalRecordRead
              ? (patient) {
                  final id = patient.id;
                  unawaited(
                    showClinicalRecord(
                      context,
                      session: _session,
                      patientId: id,
                    ),
                  );
                }
              : null,
          onOpenRecipes: capabilities.recipesRead || capabilities.recipeCreate
              ? (patient) => unawaited(
                  showClinicalDocuments(
                    context,
                    session: _session,
                    patientId: patient.id,
                    section: ClinicalDocumentsSection.recipes,
                  ),
                )
              : null,
          onOpenDocuments:
              capabilities.documentsRead || capabilities.documentCreate
              ? (patient) => unawaited(
                  showClinicalDocuments(
                    context,
                    session: _session,
                    patientId: patient.id,
                    section: ClinicalDocumentsSection.documents,
                  ),
                )
              : null,
          onOpenTreatments: _canWork(ClinicalPatientWorkArea.treatments)
              ? (p) => unawaited(
                  _workflow(
                    ClinicalPatientWorkArea.treatments,
                    patientId: p.id,
                  ),
                )
              : null,
          onOpenPlans: _canWork(ClinicalPatientWorkArea.plans)
              ? (p) => unawaited(
                  _workflow(ClinicalPatientWorkArea.plans, patientId: p.id),
                )
              : null,
          onOpenTherapies: _canWork(ClinicalPatientWorkArea.therapies)
              ? (p) => unawaited(
                  _workflow(ClinicalPatientWorkArea.therapies, patientId: p.id),
                )
              : null,
          onOpenCamera: _canWork(ClinicalPatientWorkArea.camera)
              ? (p) => unawaited(
                  _workflow(ClinicalPatientWorkArea.camera, patientId: p.id),
                )
              : null,
          onOpenPostSurgical: _canWork(ClinicalPatientWorkArea.postSurgical)
              ? (p) => unawaited(
                  _workflow(
                    ClinicalPatientWorkArea.postSurgical,
                    patientId: p.id,
                  ),
                )
              : null,
        ),
        ClinicSection.patients
            when capabilities.allows('patient_registration_link') =>
          RegistrationOnlyPatients(
            session: _session,
            onBack: () => _open(ClinicSection.home),
            onGenerate: () => unawaited(_registrationLink()),
          ),
        ClinicSection.agenda when capabilities.agendaRead => AgendaScreen(
          snapshot: snapshot,
          onBack: () => _open(ClinicSection.home),
          onSeries:
              capabilities.allows('workspace_clinical_series') &&
                  _workspace.data?.any(
                        (module) => module.key == 'clinical/series',
                      ) ==
                      true
              ? () => unawaited(
                  showClinicalWorkspace(
                    context,
                    session: _session,
                    module: _workspace.data!.singleWhere(
                      (module) => module.key == 'clinical/series',
                    ),
                    onSaved: () {
                      _agenda.refresh();
                      unawaited(_workspace.load());
                    },
                  ),
                )
              : null,
          onAvailability:
              capabilities.allows('workspace_clinical_availability') &&
                  _workspace.data?.any(
                        (module) => module.key == 'clinical/availability',
                      ) ==
                      true
              ? () => unawaited(
                  showClinicalWorkspace(
                    context,
                    session: _session,
                    module: _workspace.data!.singleWhere(
                      (module) => module.key == 'clinical/availability',
                    ),
                    onSaved: () => unawaited(_workspace.load()),
                  ),
                )
              : null,
          onDateChanged: (value) {
            setState(() => _date = value);
            _session.selectedDate = value;
            _agenda.selectDate(value);
          },
          readStatus: _status(_agenda),
          initialQuery: _agenda.query,
          initialPeriod: _agenda.period,
          initialView: _agendaView,
          calendar: _agenda.data?.calendar,
          onViewChanged: (view) {
            setState(() => _agendaView = view);
            _session.selectedAgendaView = view;
            _agenda.refresh();
          },
          onCalendarChanged: (selection) {
            setState(() {
              _date = selection.date;
              _agendaView = selection.view;
            });
            _session.selectedDate = selection.date;
            _session.selectedAgendaView = selection.view;
            _agenda.selectDate(selection.date);
          },
          onSearch: _agenda.search,
          onPeriod: _agenda.selectPeriod,
          onOpenAppointment: _appointment,
          onCreateAppointment: capabilities.agendaCreate
              ? () => _edit(ClinicalFormResource.appointment)
              : null,
        ),
        ClinicSection.functions => FunctionsScreen(
          company: bootstrap.company,
          connected: true,
          onBack: () => _open(ClinicSection.home),
          activeActions: {
            for (final entry in const {
              'camara_citas': 'camara_hiperbarica',
              'postquirurgicas_citas': 'terapias_postquirurgicas',
            }.entries)
              if (capabilities.allows('linked_control_read_${entry.value}'))
                entry.key: () => unawaited(
                  showAppointmentControls(
                    context,
                    session: _session,
                    kind: entry.value,
                  ),
                ),
            if (capabilities.allows('invoices_read') &&
                const ['payment_create', 'payment_edit', 'payment_void'].any(
                  (action) => capabilities.allows('invoice_action_$action'),
                ))
              'cobros': () => _open(ClinicSection.invoices),
            for (final entry in const {
              'proveedores': 'operations/suppliers',
              'compras': 'operations/purchases',
              'recibos': 'operations/receipts',
              'configuracion': 'administration/clinical',
              'usuarios': 'administration/users',
              'empresa': 'administration/company',
              'catalogo_tratamientos': 'administration/agenda_catalog',
              'configuracion_avanzada': 'administration/advanced',
              'configuracion_crm': 'administration/communication',
              'antecedentes': 'clinical/antecedents',
              'evaluaciones': 'clinical/evaluation',
              'gastos_adicionales': 'clinical/expenses',
              'plantillas_recetas': 'administration/recipe_templates',
            }.entries)
              if (_workspace.data?.any((module) => module.key == entry.value) ==
                      true &&
                  capabilities.allows(
                    'workspace_${entry.value.replaceAll('/', '_')}',
                  ))
                entry.key: () => unawaited(
                  showClinicalWorkspace(
                    context,
                    session: _session,
                    module: _workspace.data!.singleWhere(
                      (module) => module.key == entry.value,
                    ),
                    onSaved: () => unawaited(_workspace.load()),
                  ),
                ),
            if (capabilities.allows('products_read'))
              'catalogo_productos': () => unawaited(
                showClinicalProducts(
                  context,
                  session: _session,
                  mode: 'catalog',
                ),
              ),
            if (capabilities.allows('product_create'))
              'crear_producto': () => unawaited(_newProduct()),
            if (capabilities.allows('stock_lot_create'))
              'entradas_lotes': () => unawaited(
                showStockOperation(
                  context,
                  session: _session,
                  operation: 'lot',
                ),
              ),
            if (capabilities.allows('stock_transfer')) ...{
              'traslado_avanzado': () => unawaited(
                showStockOperation(
                  context,
                  session: _session,
                  operation: 'transfer',
                ),
              ),
              'transferencias': () => unawaited(
                showStockOperation(
                  context,
                  session: _session,
                  operation: 'transfer',
                ),
              ),
            },
            if (capabilities.allows('inventory_history_read'))
              'kardex': () =>
                  unawaited(showProductHistory(context, session: _session)),
            for (final entry in {
              'tratamientos': ClinicalPatientWorkArea.treatments,
              'planes_tratamiento': ClinicalPatientWorkArea.plans,
              'terapias': ClinicalPatientWorkArea.therapies,
              'registrar_terapia': ClinicalPatientWorkArea.registerTherapy,
              'camara': ClinicalPatientWorkArea.camera,
              'postquirurgicas': ClinicalPatientWorkArea.postSurgical,
            }.entries)
              if (_canWork(entry.value) &&
                  (entry.value == ClinicalPatientWorkArea.treatments ||
                      capabilities.patientsList))
                entry.key: () => unawaited(_workflow(entry.value)),
            if (capabilities.patientsList &&
                (capabilities.recipesRead || capabilities.recipeCreate))
              'recetas': () =>
                  unawaited(_chooseDocuments(ClinicalDocumentsSection.recipes)),
            if (!(capabilities.patientsList &&
                    (capabilities.recipesRead || capabilities.recipeCreate)) &&
                capabilities.allows('clinical_delivery_recipe'))
              'recetas': () => unawaited(
                showClinicalDeliveryComposer(
                  context,
                  session: _session,
                  kind: 'recipe',
                ),
              ),
            if (capabilities.patientsList &&
                (capabilities.documentsRead || capabilities.documentCreate))
              'anexos': () => unawaited(
                _chooseDocuments(ClinicalDocumentsSection.documents),
              ),
            if (capabilities.manualsRead)
              'manuales': () => unawaited(
                showClinicalDocuments(
                  context,
                  session: _session,
                  patientId: '',
                  section: ClinicalDocumentsSection.manuals,
                ),
              ),
            if (!capabilities.manualsRead &&
                capabilities.allows('clinical_delivery_manuals'))
              'manuales': () => unawaited(
                showClinicalDeliveryComposer(
                  context,
                  session: _session,
                  kind: 'manuals',
                ),
              ),
            if (capabilities.patientsList && capabilities.clinicalRecordRead)
              'expediente': () => _open(ClinicSection.patients),
            if (capabilities.patientsList && capabilities.clinicalNoteCreate)
              'registrar_historia': () => _open(ClinicSection.patients),
          },
        ),
        _ => _NativePending(
          title: _section.title,
          onBack: () => _open(ClinicSection.home),
        ),
      };
      return Scaffold(
        body: SafeArea(
          bottom: false,
          child: Column(
            children: [
              Padding(
                padding: const EdgeInsets.symmetric(
                  horizontal: 14,
                  vertical: 4,
                ),
                child: Row(
                  children: [
                    Expanded(
                      child: Text(
                        'CONEXIÓN CLÍNICA · ACCESO AUTORIZADO',
                        style: const TextStyle(
                          fontSize: 10,
                          fontWeight: FontWeight.w800,
                          color: ClinicColors.muted,
                        ),
                      ),
                    ),
                    IconButton(
                      tooltip: 'Cerrar sesión',
                      onPressed: _session.logout,
                      icon: const Icon(Icons.logout, size: 21),
                    ),
                  ],
                ),
              ),
              if (_session.saveWarning != null)
                ClinicalSaveWarningBanner(
                  session: _session,
                  onReview: _reviewSaveWarning(),
                ),
              if (_session.administrativeReviewNotice != null)
                ClinicalAdministrativeReviewBanner(
                  session: _session,
                  onReview:
                      _workspace.data?.any(
                                (module) =>
                                    module.key == 'operations/purchases' &&
                                    module.canRead,
                              ) ==
                              true &&
                          capabilities.allows('workspace_operations_purchases')
                      ? () => unawaited(
                          showClinicalWorkspace(
                            context,
                            session: _session,
                            module: _workspace.data!.singleWhere(
                              (module) => module.key == 'operations/purchases',
                            ),
                            onSaved: () => unawaited(_workspace.load()),
                          ),
                        )
                      : null,
                ),
              Expanded(
                child: Stack(
                  fit: StackFit.expand,
                  children: [
                    // Like the trained app, tab changes keep an opened invoice
                    // draft in RAM. Never mount/fetch before its first opening.
                    // Session privacy still clears it on suspension or logout.
                    if (_invoiceOpened && capabilities.allows('invoice_create'))
                      Offstage(
                        key: ValueKey(
                          '${bootstrap.company.slug}-invoice-draft',
                        ),
                        offstage: _section != ClinicSection.quickInvoice,
                        child: TickerMode(
                          enabled: _section == ClinicSection.quickInvoice,
                          child: ClinicalQuickInvoiceScreen(
                            session: _session,
                            active: _section == ClinicSection.quickInvoice,
                            onBack: () => _open(ClinicSection.home),
                            onInvoices: capabilities.allows('invoices_read')
                                ? () => _open(ClinicSection.invoices)
                                : null,
                          ),
                        ),
                      ),
                    if (_section != ClinicSection.quickInvoice ||
                        !capabilities.allows('invoice_create'))
                      KeyedSubtree(
                        key: ValueKey(
                          '${bootstrap.company.slug}-${_section.name}',
                        ),
                        child: screen,
                      ),
                  ],
                ),
              ),
            ],
          ),
        ),
        bottomNavigationBar: Container(
          decoration: const BoxDecoration(
            color: Colors.white,
            border: Border(top: BorderSide(color: ClinicColors.line)),
          ),
          child: SafeArea(
            top: false,
            child: Row(
              children: [
                _nav(ClinicSection.home, 'Inicio'),
                if (capabilities.patientsList ||
                    capabilities.allows('patient_registration_link'))
                  _nav(ClinicSection.patients, 'Pacientes'),
                if (capabilities.agendaCreate)
                  Expanded(
                    child: Center(
                      heightFactor: 1,
                      child: Container(
                        margin: const EdgeInsets.symmetric(vertical: 8),
                        decoration: BoxDecoration(
                          borderRadius: BorderRadius.circular(21),
                          gradient: const LinearGradient(
                            colors: [ClinicColors.pink, ClinicColors.teal],
                          ),
                        ),
                        child: IconButton(
                          tooltip: 'Crear cita',
                          onPressed: () =>
                              _edit(ClinicalFormResource.appointment),
                          icon: const Icon(
                            Icons.add,
                            color: Colors.white,
                            size: 34,
                          ),
                        ),
                      ),
                    ),
                  ),
                if (capabilities.agendaRead)
                  _nav(ClinicSection.agenda, 'Citas'),
                if (capabilities.allows('invoice_create'))
                  _nav(ClinicSection.quickInvoice, 'Facturar')
                else if (capabilities.allows('invoices_read'))
                  _nav(ClinicSection.invoices, 'Facturas'),
              ],
            ),
          ),
        ),
      );
    },
  );

  Widget _nav(ClinicSection section, String label) => Expanded(
    child: InkWell(
      key: ValueKey('nav-${section.name}'),
      onTap: () => _open(section),
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 2),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Icon(
              section.icon,
              color: _section == section
                  ? ClinicColors.teal
                  : ClinicColors.navy,
              size: 27,
            ),
            const SizedBox(height: 3),
            Text(
              label,
              maxLines: 1,
              style: const TextStyle(fontSize: 10, fontWeight: FontWeight.w700),
            ),
          ],
        ),
      ),
    ),
  );
}

class _NativePending extends StatelessWidget {
  const _NativePending({required this.title, required this.onBack});
  final String title;
  final VoidCallback onBack;
  @override
  Widget build(BuildContext context) => ListView(
    padding: const EdgeInsets.all(22),
    children: [
      TextButton.icon(
        onPressed: onBack,
        icon: const Icon(Icons.arrow_back),
        label: const Text('Volver al panel'),
      ),
      const SizedBox(height: 22),
      ClinicCard(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              title,
              style: const TextStyle(fontSize: 24, fontWeight: FontWeight.w800),
            ),
            const SizedBox(height: 14),
            const ClinicStatusChip(
              label: 'Adaptación nativa pendiente',
              icon: Icons.info_outline,
            ),
            const SizedBox(height: 16),
            const Text(
              'Esta primera conexión permite consultar pacientes y citas. Esta sección todavía no está conectada; no se abrirá una página web ni se mostrarán datos ficticios como si fueran reales.',
            ),
          ],
        ),
      ),
    ],
  );
}

Future<void> _showScopedDetail<T>(
  BuildContext context, {
  required ClinicalSessionController session,
  required Future<T> Function() load,
  required Widget Function(BuildContext, T) builder,
  bool sourceScoped = false,
}) => showModalBottomSheet<void>(
  context: context,
  isScrollControlled: true,
  useSafeArea: true,
  showDragHandle: true,
  builder: (context) => _ScopedDetail(
    session: session,
    load: load,
    builder: builder,
    sourceScoped: sourceScoped,
  ),
);

class _ScopedDetail<T> extends StatefulWidget {
  const _ScopedDetail({
    required this.session,
    required this.load,
    required this.builder,
    required this.sourceScoped,
  });
  final ClinicalSessionController session;
  final Future<T> Function() load;
  final Widget Function(BuildContext, T) builder;
  final bool sourceScoped;
  @override
  State<_ScopedDetail<T>> createState() => _ScopedDetailState<T>();
}

class _ScopedDetailState<T> extends State<_ScopedDetail<T>> {
  late final int _scope;
  late final int _sourceScope;
  T? _value;
  ClinicalFailure? _failure;
  bool _loading = true;
  @override
  void initState() {
    super.initState();
    _scope = widget.session.generation;
    _sourceScope = widget.session.sourceGeneration;
    widget.session.addListener(_discardPrivateValue);
    _load();
  }

  void _discardPrivateValue() {
    if (!widget.session.ready ||
        _scope != widget.session.generation ||
        (widget.sourceScoped &&
            _sourceScope != widget.session.sourceGeneration)) {
      // Discard the record itself, not only the widget that paints it.
      _value = null;
    }
  }

  @override
  void dispose() {
    widget.session.removeListener(_discardPrivateValue);
    _value = null;
    super.dispose();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _failure = null;
      _value = null;
    });
    try {
      final value = await widget.load();
      if (mounted &&
          widget.session.ready &&
          _scope == widget.session.generation &&
          (!widget.sourceScoped ||
              _sourceScope == widget.session.sourceGeneration)) {
        setState(() {
          _value = value;
          _loading = false;
        });
      }
    } catch (error) {
      if (!mounted ||
          !widget.session.ready ||
          _scope != widget.session.generation ||
          (widget.sourceScoped &&
              _sourceScope != widget.session.sourceGeneration)) {
        return;
      }
      final failure = error is ClinicalFailure
          ? error
          : const ClinicalFailure('network_unavailable');
      if (failure.endsSession) {
        widget.session.invalidate(failure);
        return;
      }
      if (failure.code.startsWith('source_')) {
        widget.session.invalidateSource(failure);
      }
      setState(() {
        _failure = failure;
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: widget.session,
    builder: (context, _) {
      if (!widget.session.ready || _scope != widget.session.generation) {
        return const SizedBox.shrink();
      }
      if (widget.sourceScoped &&
          _sourceScope != widget.session.sourceGeneration) {
        return Padding(
          padding: const EdgeInsets.all(24),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              ClinicReadFeedback(
                status: ClinicReadStatus(
                  error: widget.session.sourceFailure?.message ?? 'La autorización de la agenda cambió. Cerrá este detalle y consultá nuevamente.',
                ),
              ),
              const SizedBox(height: 16),
              FilledButton(
                onPressed: () => Navigator.pop(context),
                child: const Text('Cerrar'),
              ),
            ],
          ),
        );
      }
      if (_value != null) return widget.builder(context, _value as T);
      return FractionallySizedBox(
        heightFactor: .6,
        child: Padding(
          padding: const EdgeInsets.all(22),
          child: ClinicReadFeedback(
            status: ClinicReadStatus(
              loading: _loading,
              error: _failure?.message,
              onRetry: _load,
            ),
          ),
        ),
      );
    },
  );
}

class _PatientDetails extends StatelessWidget {
  const _PatientDetails({
    required this.values,
    this.onEdit,
    this.onRecord,
    this.onRecipes,
    this.onDocuments,
    this.onTreatments,
    this.onPlans,
    this.onTherapies,
    this.onCamera,
    this.onPostSurgical,
    this.onMoreClinical,
    this.onPhotos,
  });
  final Map<String, dynamic> values;
  final VoidCallback? onEdit;
  final VoidCallback? onRecord;
  final VoidCallback? onMoreClinical;
  final VoidCallback? onPhotos;
  final VoidCallback? onRecipes, onDocuments;
  final VoidCallback? onTreatments,
      onPlans,
      onTherapies,
      onCamera,
      onPostSurgical;
  @override
  Widget build(BuildContext context) => FractionallySizedBox(
    heightFactor: .85,
    child: ListView(
      padding: const EdgeInsets.fromLTRB(22, 4, 22, 28),
      children: [
        const ClinicStatusChip(
          label: 'Consulta autorizada',
          icon: Icons.visibility_outlined,
        ),
        const SizedBox(height: 18),
        Text(
          values['name']!,
          style: const TextStyle(fontSize: 24, fontWeight: FontWeight.w800),
        ),
        const SizedBox(height: 18),
        for (final item in const {
          'record_code': 'Expediente',
          'document_number': 'Documento',
          'birth_date': 'Fecha de nacimiento',
          'sex': 'Sexo',
          'phone': 'Teléfono',
          'whatsapp': 'WhatsApp',
          'email': 'Correo',
          'address': 'Dirección',
        }.entries)
          if (values.containsKey(item.key) && values[item.key] != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 16),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    item.value,
                    style: const TextStyle(
                      color: ClinicColors.muted,
                      fontSize: 12,
                    ),
                  ),
                  const SizedBox(height: 5),
                  Text(
                    values[item.key]!,
                    style: const TextStyle(fontWeight: FontWeight.w700),
                  ),
                ],
              ),
            ),
        Text(
          onEdit == null ? 'Los campos mostrados dependen de tus permisos.' : 'Podés editar los datos del paciente usando los permisos actuales del sistema.',
          style: const TextStyle(color: ClinicColors.muted, height: 1.5),
        ),
        const SizedBox(height: 22),
        for (final entry in <String, VoidCallback?>{
          'Tratamientos': onTreatments,
          'Planes por paciente': onPlans,
          'Terapias': onTherapies,
          'Cámara hiperbárica': onCamera,
          'Seguimiento postquirúrgico': onPostSurgical,
          'Más opciones clínicas': onMoreClinical,
        }.entries)
          if (entry.value != null)
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: FilledButton.icon(
                onPressed: entry.value,
                icon: const Icon(Icons.medical_services_outlined),
                label: Text(entry.key),
              ),
            ),
        if (onRecipes != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: FilledButton.icon(
              onPressed: onRecipes,
              icon: const Icon(Icons.medication_outlined),
              label: const Text('Recetas'),
            ),
          ),
        if (onPhotos != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: OutlinedButton.icon(
              key: const Key('patient-photos'),
              onPressed: onPhotos,
              icon: const Icon(Icons.photo_outlined),
              label: const Text('Foto del paciente'),
            ),
          ),
        if (onDocuments != null)
          Padding(
            padding: const EdgeInsets.only(bottom: 12),
            child: FilledButton.icon(
              onPressed: onDocuments,
              icon: const Icon(Icons.description_outlined),
              label: const Text('Exámenes y documentos'),
            ),
          ),
        if (onRecord != null) ...[
          FilledButton.icon(
            key: const Key('open-native-record'),
            onPressed: onRecord,
            icon: const Icon(Icons.folder_shared_outlined),
            label: const Text('Ver expediente clínico'),
          ),
          const SizedBox(height: 12),
        ],
        if (onEdit != null) ...[
          FilledButton.icon(
            key: const Key('edit-native-patient'),
            onPressed: onEdit,
            icon: const Icon(Icons.edit_outlined),
            label: const Text('Editar paciente'),
          ),
          const SizedBox(height: 12),
        ],
        FilledButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cerrar'),
        ),
      ],
    ),
  );
}
