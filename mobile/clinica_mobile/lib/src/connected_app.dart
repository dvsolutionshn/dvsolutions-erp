import 'dart:async';

import 'package:flutter/material.dart';

import 'clinical_api.dart';
import 'clinical_state.dart';
import 'models.dart';
import 'screens/agenda_screen.dart';
import 'screens/clinical_login_screen.dart';
import 'screens/home_screen.dart';
import 'screens/patients_screen.dart';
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

  @override
  void initState() {
    super.initState();
    _generation = widget.session.generation;
    widget.session.addListener(_sessionChanged);
    WidgetsBinding.instance.addObserver(this);
  }

  void _sessionChanged() {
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
      widget.session.suspend();
    } else if (state == AppLifecycleState.resumed && widget.session.suspended) {
      unawaited(widget.session.refreshAuthorization());
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    widget.session.removeListener(_sessionChanged);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: widget.session,
    builder: (context, _) {
      final session = widget.session;
      if (session.suspended) {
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
      return ClinicalLoginScreen(session: session);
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
  ClinicSection _section = ClinicSection.home;
  late DateTime _date;
  ClinicalSessionController get _session => widget.session;

  @override
  void initState() {
    super.initState();
    _date = _session.selectedDate;
    _section = _session.selectedSection;
    final capabilities = _session.bootstrap!.capabilities;
    if ((_section == ClinicSection.patients && !capabilities.patientsList) ||
        (_section == ClinicSection.agenda && !capabilities.agendaRead)) {
      _section = ClinicSection.home;
    }
    _patients = ClinicalReadController(
      _session,
      (query, date, period, page) =>
          _session.api.patients(query: query, page: page),
    );
    _agenda = ClinicalReadController(
      _session,
      (query, date, period, page) => _session.api.agenda(
        date: date,
        query: query,
        period: period,
        page: page,
      ),
      sourceScoped: true,
    );
    _agenda.date = clinicDate(_date);
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted || !_session.ready) return;
      if (_session.bootstrap!.capabilities.patientsList) _patients.refresh();
      if (_session.bootstrap!.capabilities.agendaRead) _agenda.refresh();
    });
  }

  @override
  void dispose() {
    _patients.dispose();
    _agenda.dispose();
    super.dispose();
  }

  void _open(ClinicSection section) {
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
      builder: (context, values) => _PatientDetails(values: values),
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
      builder: (context, item) =>
          ClinicAppointmentDetails(appointment: item, isPreview: false),
    );
  }

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: Listenable.merge([_patients, _agenda]),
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
          showAgenda: capabilities.agendaRead,
        ),
        ClinicSection.patients when capabilities.patientsList => PatientsScreen(
          snapshot: snapshot,
          onBack: () => _open(ClinicSection.home),
          readStatus: _status(_patients),
          initialQuery: _patients.query,
          onSearch: _patients.search,
          onOpenPatient: capabilities.patientDetail ? _patient : null,
        ),
        ClinicSection.agenda when capabilities.agendaRead => AgendaScreen(
          snapshot: snapshot,
          onBack: () => _open(ClinicSection.home),
          onDateChanged: (value) {
            setState(() => _date = value);
            _session.selectedDate = value;
            _agenda.selectDate(value);
          },
          readStatus: _status(_agenda),
          initialQuery: _agenda.query,
          initialPeriod: _agenda.period,
          onSearch: _agenda.search,
          onPeriod: _agenda.selectPeriod,
          onOpenAppointment: _appointment,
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
                    const Expanded(
                      child: Text(
                        'CONEXIÓN CLÍNICA · SÓLO CONSULTA',
                        style: TextStyle(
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
              Expanded(
                child: KeyedSubtree(
                  key: ValueKey('${bootstrap.company.slug}-${_section.name}'),
                  child: screen,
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
                if (capabilities.patientsList)
                  _nav(ClinicSection.patients, 'Pacientes'),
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
                        tooltip: 'Crear cita · pendiente',
                        onPressed: () => showClinicPreview(
                          context,
                          title: 'Crear cita',
                          isPreview: false,
                        ),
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
                _nav(ClinicSection.quickInvoice, 'Facturar'),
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
  const _PatientDetails({required this.values});
  final Map<String, dynamic> values;
  @override
  Widget build(BuildContext context) => FractionallySizedBox(
    heightFactor: .85,
    child: ListView(
      padding: const EdgeInsets.fromLTRB(22, 4, 22, 28),
      children: [
        const ClinicStatusChip(
          label: 'Consulta autorizada · sólo lectura',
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
        const Text(
          'Los campos mostrados dependen de tus permisos. La edición aún no está conectada en el cliente nativo.',
          style: TextStyle(color: ClinicColors.muted, height: 1.5),
        ),
        const SizedBox(height: 22),
        FilledButton(
          onPressed: () => Navigator.pop(context),
          child: const Text('Cerrar'),
        ),
      ],
    ),
  );
}
