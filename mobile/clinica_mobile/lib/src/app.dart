import 'package:flutter/material.dart';
import 'package:flutter_localizations/flutter_localizations.dart';

import 'models.dart';
import 'clinical_api.dart';
import 'clinical_state.dart';
import 'connected_app.dart';
import 'preview_repository.dart';
import 'screens/agenda_screen.dart';
import 'screens/home_screen.dart';
import 'screens/patients_screen.dart';
import 'screens/functions_screen.dart';
import 'screens/pending_screen.dart';
import 'theme.dart';

/// Default remains offline. Live mode needs both an explicit HTTPS origin and
/// the compile-time enable flag; synthetic data is never a network fallback.
class ClinicNativeApp extends StatefulWidget {
  const ClinicNativeApp({
    super.key,
    this.previewEnabled = false,
    this.config,
    this.session,
  });
  final bool previewEnabled;
  final ClinicalApiConfig? config;
  final ClinicalSessionController? session;

  @override
  State<ClinicNativeApp> createState() => _ClinicNativeAppState();
}

class _ClinicNativeAppState extends State<ClinicNativeApp> {
  late bool _preview = widget.previewEnabled;
  late final ClinicalApiConfig _config;
  ClinicalSessionController? _session;
  bool _ownsSession = false;

  @override
  void initState() {
    super.initState();
    _config = widget.config ?? ClinicalApiConfig.fromEnvironment();
    if (_config.enabled && !_preview) {
      _session = widget.session;
      if (_session == null) {
        _ownsSession = true;
        _session = ClinicalSessionController(
          ClinicalApiClient(
            config: _config,
            transport: HttpClinicalTransport(),
            vault: SecureDeviceCredentialVault(),
          ),
        );
      }
    }
  }

  @override
  void dispose() {
    if (_ownsSession) _session?.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => MaterialApp(
    title: _preview || !_config.enabled ? 'Clínica · Vista previa' : 'Clínica',
    debugShowCheckedModeBanner: false,
    theme: buildClinicTheme(),
    locale: const Locale('es'),
    supportedLocales: const [Locale('es')],
    localizationsDelegates: GlobalMaterialLocalizations.delegates,
    home: _preview
        ? const ClinicPreviewShell()
        : _session != null
        ? ClinicalConnectedEntry(session: _session!)
        : Scaffold(
            body: SafeArea(
              child: Center(
                child: ConstrainedBox(
                  constraints: const BoxConstraints(maxWidth: 450),
                  child: SingleChildScrollView(
                    padding: const EdgeInsets.all(28),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        const Icon(
                          Icons.local_hospital_outlined,
                          size: 58,
                          color: Color(0xFF185D68),
                        ),
                        const SizedBox(height: 20),
                        const Text(
                          'App clínica nativa',
                          style: TextStyle(
                            fontSize: 26,
                            fontWeight: FontWeight.w800,
                          ),
                        ),
                        const SizedBox(height: 14),
                        const Text(
                          'La conexión clínica todavía no está habilitada. Esta versión no inicia sesiones, no muestra pacientes reales y no guarda información en el servidor.',
                          textAlign: TextAlign.center,
                        ),
                        const SizedBox(height: 24),
                        FilledButton(
                          onPressed: () => setState(() => _preview = true),
                          child: const Text(
                            'Ver vista previa con datos ficticios',
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
  );
}

class ClinicPreviewShell extends StatefulWidget {
  const ClinicPreviewShell({super.key});
  @override
  State<ClinicPreviewShell> createState() => _ClinicPreviewShellState();
}

class _ClinicPreviewShellState extends State<ClinicPreviewShell> {
  final _repository = PreviewRepository();
  ClinicCompany _company = clinicCompanies.first;
  DateTime _date = DateTime.now();
  ClinicSection _section = ClinicSection.home;

  void _open(ClinicSection section) => setState(() => _section = section);

  Future<void> _chooseCompany() async {
    final selected = await showModalBottomSheet<ClinicCompany>(
      context: context,
      showDragHandle: true,
      builder: (context) => SafeArea(
        child: ListView(
          shrinkWrap: true,
          children: [
            const Padding(
              padding: EdgeInsets.all(16),
              child: Text(
                'Empresa activa · Vista previa',
                style: TextStyle(fontWeight: FontWeight.w800, fontSize: 18),
              ),
            ),
            for (final company in clinicCompanies)
              ListTile(
                leading: CircleAvatar(child: Text(company.initial)),
                title: Text(company.name),
                trailing: company.slug == _company.slug
                    ? const Icon(Icons.check)
                    : null,
                onTap: () => Navigator.pop(context, company),
              ),
          ],
        ),
      ),
    );
    if (selected != null && mounted) setState(() => _company = selected);
  }

  @override
  Widget build(BuildContext context) {
    final snapshot = _repository.load(_company, _date);
    final screen = switch (_section) {
      ClinicSection.home => HomeScreen(
        snapshot: snapshot,
        onOpen: _open,
        onCompanyTap: _chooseCompany,
      ),
      ClinicSection.agenda => AgendaScreen(
        snapshot: snapshot,
        onDateChanged: (date) => setState(() => _date = date),
        onBack: () => _open(ClinicSection.home),
      ),
      ClinicSection.patients => PatientsScreen(
        snapshot: snapshot,
        onBack: () => _open(ClinicSection.home),
      ),
      ClinicSection.functions => FunctionsScreen(
        company: _company,
        onBack: () => _open(ClinicSection.home),
      ),
      _ => PendingNativeScreen(
        title: _section.title,
        onBack: () => _open(ClinicSection.home),
      ),
    };
    return Scaffold(
      body: SafeArea(
        bottom: false,
        child: Column(
          children: [
            Container(
              key: const Key('preview-banner'),
              width: double.infinity,
              color: const Color(0xFFFFE9B4),
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
              child: const Text(
                'VISTA PREVIA · DATOS FICTICIOS · SIN CONEXIÓN',
                textAlign: TextAlign.center,
                style: TextStyle(fontSize: 10, fontWeight: FontWeight.w800),
              ),
            ),
            Expanded(
              child: AnimatedSwitcher(
                duration: const Duration(milliseconds: 150),
                child: KeyedSubtree(
                  key: ValueKey('${_company.slug}-${_section.name}'),
                  child: screen,
                ),
              ),
            ),
          ],
        ),
      ),
      bottomNavigationBar: _bottomNavigation(),
    );
  }

  Widget _bottomNavigation() => Container(
    decoration: const BoxDecoration(
      color: Colors.white,
      border: Border(top: BorderSide(color: Color(0xFFDBE6ED))),
    ),
    child: SafeArea(
      top: false,
      child: Row(
        children: [
          _nav(ClinicSection.home, 'Inicio'),
          _nav(ClinicSection.patients, 'Pacientes'),
          Expanded(
            child: Padding(
              padding: const EdgeInsets.symmetric(vertical: 8),
              child: Center(
                heightFactor: 1,
                child: Container(
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(21),
                    gradient: const LinearGradient(
                      begin: Alignment.topLeft,
                      end: Alignment.bottomRight,
                      colors: [Color(0xFFE675A0), Color(0xFF22B8AD)],
                    ),
                  ),
                  child: IconButton(
                    tooltip: 'Crear cita · Vista previa',
                    onPressed: () => _pendingDialog(context, 'Crear cita'),
                    icon: const Icon(Icons.add, size: 34, color: Colors.white),
                  ),
                ),
              ),
            ),
          ),
          _nav(ClinicSection.agenda, 'Citas'),
          _nav(ClinicSection.quickInvoice, 'Facturar'),
        ],
      ),
    ),
  );

  Widget _nav(ClinicSection section, String label) => Expanded(
    child: Semantics(
      selected: _section == section,
      button: true,
      label: label,
      child: InkWell(
        key: ValueKey('nav-${section.name}'),
        onTap: () => _open(section),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 2, vertical: 12),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Icon(
                section.icon,
                color: _section == section
                    ? const Color(0xFF159C91)
                    : const Color(0xFF12324A),
                size: 27,
              ),
              const SizedBox(height: 3),
              Text(
                label,
                maxLines: 1,
                style: TextStyle(
                  fontSize: 10,
                  fontWeight: FontWeight.w700,
                  color: _section == section
                      ? const Color(0xFF159C91)
                      : const Color(0xFF6E8191),
                ),
              ),
            ],
          ),
        ),
      ),
    ),
  );
}

void _pendingDialog(BuildContext context, String title) => showDialog<void>(
  context: context,
  builder: (context) => AlertDialog(
    title: Text(title),
    content: const Text(
      'Esta operación todavía no está conectada. La vista previa no crea ni modifica datos reales.',
    ),
    actions: [
      TextButton(
        onPressed: () => Navigator.pop(context),
        child: const Text('Entendido'),
      ),
    ],
  ),
);
