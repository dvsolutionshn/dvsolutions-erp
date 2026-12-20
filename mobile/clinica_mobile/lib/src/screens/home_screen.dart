import 'package:flutter/material.dart';

import '../models.dart';
import '../theme.dart';
import '../widgets.dart';

class HomeScreen extends StatelessWidget {
  const HomeScreen({
    super.key,
    required this.snapshot,
    required this.onOpen,
    required this.onCompanyTap,
    this.showPatients = true,
    this.showAgenda = true,
    this.showRegistrationEntry = false,
    this.showProducts = true,
    this.showQuickInvoice = true,
    this.showInvoices = true,
    this.productsDescription,
    this.productsBadge,
  });

  final ClinicSnapshot snapshot;
  final ValueChanged<ClinicSection> onOpen;
  final VoidCallback onCompanyTap;
  final bool showPatients;
  final bool showAgenda;
  final bool showRegistrationEntry;
  final bool showProducts;
  final bool showQuickInvoice, showInvoices;
  final String? productsDescription, productsBadge;

  @override
  Widget build(BuildContext context) {
    final dayAppointments = snapshot.appointments.where(
      (item) => DateUtils.isSameDay(item.displayStart, snapshot.date),
    );
    final pending = dayAppointments
        .where(
          (item) => ![
            'cancelada',
            'realizada',
            'atendida',
            'finalizada',
          ].contains(item.status.toLowerCase()),
        )
        .length;
    final isToday = DateUtils.isSameDay(snapshot.date, DateTime.now());
    return Align(
      alignment: Alignment.topCenter,
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 760),
        child: SingleChildScrollView(
          key: const PageStorageKey('clinic-home-scroll'),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              _HomeHero(
                snapshot: snapshot,
                appointments: snapshot.isPreview
                    ? dayAppointments.length
                    : snapshot.appointmentTotal,
                pending: snapshot.isPreview
                    ? pending
                    : snapshot.pendingAppointmentTotal,
                dayLabel: isToday
                    ? 'Citas programadas hoy'
                    : 'Citas del día seleccionado',
                onCompanyTap: onCompanyTap,
              ),
              Padding(
                padding: const EdgeInsets.fromLTRB(14, 24, 14, 28),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    const ClinicSectionHeader(
                      eyebrow: 'Inicio rápido',
                      title: '¿Qué desea hacer ahora?',
                    ),
                    const SizedBox(height: 18),
                    if (showPatients)
                      _HomeAction(
                        section: ClinicSection.patients,
                        description: 'Buscar expedientes, revisar historial y entrar rápido a la información clínica.',
                        badge: snapshot.patientTotal == null
                            ? 'Ver pacientes'
                            : '${snapshot.patientTotal} pacientes',
                        colors: const [ClinicColors.teal, ClinicColors.blue],
                        onOpen: onOpen,
                      ),
                    if (!showPatients && showRegistrationEntry)
                      _HomeAction(
                        section: ClinicSection.patients,
                        description: 'Generar un enlace de registro de paciente nuevo con tus permisos actuales.',
                        badge: 'Generar enlace',
                        colors: const [ClinicColors.teal, ClinicColors.blue],
                        onOpen: onOpen,
                      ),
                    const SizedBox(height: 12),
                    if (showQuickInvoice)
                      _HomeAction(
                        section: ClinicSection.quickInvoice,
                        description: snapshot.isPreview
                            ? 'Revisar el flujo de factura y PDF, sin emitir documentos.'
                            : 'Seleccionar paciente, agregar productos o servicios y generar la factura.',
                        badge: snapshot.isPreview
                            ? 'Vista previa · PDF'
                            : 'Facturación rápida',
                        colors: const [ClinicColors.pink, Color(0xFF9858EA)],
                        onOpen: onOpen,
                      ),
                    const SizedBox(height: 12),
                    if (showInvoices)
                      _HomeAction(
                        section: ClinicSection.invoices,
                        description:
                            'Consultar las facturas de la empresa activa.',
                        badge: snapshot.isPreview
                            ? '${snapshot.invoiceTotal} facturas · vista previa'
                            : 'Ver facturas',
                        colors: const [Color(0xFF168B65), ClinicColors.navy2],
                        onOpen: onOpen,
                      ),
                    const SizedBox(height: 12),
                    if (showProducts)
                      _HomeAction(
                        section: ClinicSection.inventory,
                        description: productsDescription ?? 'Consultar existencias, bodegas, lotes y próximos vencimientos.',
                        badge:
                            productsBadge ??
                            (snapshot.isPreview
                                ? '${snapshot.productTotal} productos · vista previa'
                                : 'Adaptación nativa pendiente'),
                        colors: const [Color(0xFF1B8E96), ClinicColors.navy],
                        onOpen: onOpen,
                      ),
                    const SizedBox(height: 12),
                    if (showAgenda)
                      _HomeAction(
                        section: ClinicSection.agenda,
                        title: 'Calendario de citas',
                        description: snapshot.isPreview
                            ? 'Ver la agenda y revisar el detalle de las citas de demostración.'
                            : 'Consultar las citas autorizadas de la empresa activa.',
                        badge: snapshot.isPreview
                            ? '${dayAppointments.length} en el día'
                            : snapshot.appointmentTotal == null
                            ? 'Ver agenda'
                            : '${snapshot.appointmentTotal} en el día',
                        colors: const [ClinicColors.navy, ClinicColors.blue],
                        onOpen: onOpen,
                      ),
                    const SizedBox(height: 12),
                    _HomeAction(
                      section: ClinicSection.functions,
                      description: 'Clínica, operación y configuración, organizadas como en la app.',
                      badge: snapshot.isPreview
                          ? 'Accesos de demostración'
                          : 'Funciones autorizadas de tu empresa',
                      colors: const [ClinicColors.navy2, ClinicColors.teal],
                      onOpen: onOpen,
                    ),
                    const SizedBox(height: 20),
                    if (showPatients)
                      _RecentPatients(snapshot: snapshot, onOpen: onOpen),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _HomeHero extends StatelessWidget {
  const _HomeHero({
    required this.snapshot,
    required this.appointments,
    required this.pending,
    required this.dayLabel,
    required this.onCompanyTap,
  });
  final ClinicSnapshot snapshot;
  final int? appointments;
  final int? pending;
  final String dayLabel;
  final VoidCallback onCompanyTap;

  @override
  Widget build(BuildContext context) => ClipRRect(
    borderRadius: const BorderRadius.vertical(bottom: Radius.circular(34)),
    child: DecoratedBox(
      decoration: const BoxDecoration(
        gradient: LinearGradient(
          colors: [ClinicColors.navy, ClinicColors.navy2],
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
        ),
      ),
      child: Stack(
        children: [
          Positioned(
            top: 0,
            right: -38,
            child: SizedBox(
              width: 210,
              height: 210,
              child: DecoratedBox(
                decoration: BoxDecoration(
                  gradient: RadialGradient(
                    colors: [
                      ClinicColors.pink.withValues(alpha: .28),
                      Colors.transparent,
                    ],
                  ),
                ),
              ),
            ),
          ),
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 24, 20, 24),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                Row(
                  children: [
                    Container(
                      width: 54,
                      height: 54,
                      decoration: BoxDecoration(
                        color: Colors.white,
                        borderRadius: BorderRadius.circular(18),
                      ),
                      child: const Icon(
                        Icons.health_and_safety_outlined,
                        color: ClinicColors.navy,
                        size: 32,
                      ),
                    ),
                    const SizedBox(width: 12),
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'AGENDA CLÍNICA',
                            style: TextStyle(
                              color: Colors.white.withValues(alpha: .75),
                              fontSize: 10,
                              letterSpacing: 1.5,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                          const SizedBox(height: 4),
                          Text(
                            snapshot.company.name,
                            style: const TextStyle(
                              color: Colors.white,
                              fontSize: 19,
                              fontWeight: FontWeight.w800,
                            ),
                          ),
                        ],
                      ),
                    ),
                    IconButton(
                      tooltip: 'Notificaciones · vista previa',
                      onPressed: () => showClinicPreview(
                        context,
                        title: 'Notificaciones',
                        isPreview: snapshot.isPreview,
                      ),
                      icon: const Icon(
                        Icons.notifications_none_rounded,
                        color: Colors.white,
                      ),
                    ),
                  ],
                ),
                const SizedBox(height: 28),
                Text(
                  snapshot.userName.toUpperCase(),
                  style: TextStyle(
                    color: Colors.white.withValues(alpha: .75),
                    letterSpacing: 1.5,
                    fontSize: 11,
                    height: 1.5,
                  ),
                ),
                const SizedBox(height: 9),
                const Text(
                  'Tu agenda, clara\ny siempre contigo.',
                  style: TextStyle(
                    color: Colors.white,
                    fontSize: 31,
                    height: 1.1,
                    fontWeight: FontWeight.w800,
                  ),
                ),
                const SizedBox(height: 22),
                LayoutBuilder(
                  builder: (context, constraints) {
                    final first = _HeroStat(
                      value: appointments,
                      label: dayLabel,
                    );
                    final second = _HeroStat(
                      value: pending,
                      label: 'Pendientes por atender',
                    );
                    if (MediaQuery.textScalerOf(context).scale(14) > 21 ||
                        constraints.maxWidth < 245) {
                      return Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [first, const SizedBox(height: 10), second],
                      );
                    }
                    return IntrinsicHeight(
                      child: Row(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: [
                          Expanded(child: first),
                          const SizedBox(width: 10),
                          Expanded(child: second),
                        ],
                      ),
                    );
                  },
                ),
                const SizedBox(height: 18),
                Material(
                  color: Colors.white.withValues(alpha: .11),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(20),
                    side: BorderSide(
                      color: Colors.white.withValues(alpha: .22),
                    ),
                  ),
                  clipBehavior: Clip.antiAlias,
                  child: InkWell(
                    key: const ValueKey('home-company-selector'),
                    onTap: onCompanyTap,
                    child: Padding(
                      padding: const EdgeInsets.all(13),
                      child: Row(
                        children: [
                          Container(
                            width: 46,
                            height: 46,
                            alignment: Alignment.center,
                            decoration: BoxDecoration(
                              color: const Color(0xFFE8FAF7),
                              borderRadius: BorderRadius.circular(15),
                            ),
                            child: Text(
                              snapshot.company.initial,
                              style: const TextStyle(
                                color: ClinicColors.navy,
                                fontSize: 22,
                                fontWeight: FontWeight.w900,
                              ),
                            ),
                          ),
                          const SizedBox(width: 12),
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Text(
                                  'EMPRESA ACTIVA',
                                  style: TextStyle(
                                    color: Colors.white.withValues(alpha: .75),
                                    fontSize: 10,
                                    letterSpacing: 1.3,
                                  ),
                                ),
                                const SizedBox(height: 3),
                                Text(
                                  snapshot.company.name,
                                  style: const TextStyle(
                                    color: Colors.white,
                                    fontSize: 17,
                                    fontWeight: FontWeight.w800,
                                  ),
                                ),
                              ],
                            ),
                          ),
                          const SizedBox(width: 8),
                          const Icon(
                            Icons.keyboard_arrow_down,
                            color: Colors.white,
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    ),
  );
}

class _HeroStat extends StatelessWidget {
  const _HeroStat({required this.value, required this.label});
  final int? value;
  final String label;

  @override
  Widget build(BuildContext context) => Container(
    padding: const EdgeInsets.all(14),
    decoration: BoxDecoration(
      color: Colors.white.withValues(alpha: .09),
      borderRadius: BorderRadius.circular(19),
      border: Border.all(color: Colors.white.withValues(alpha: .16)),
    ),
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          value?.toString() ?? '—',
          style: const TextStyle(
            color: Colors.white,
            fontSize: 30,
            fontWeight: FontWeight.w800,
          ),
        ),
        const SizedBox(height: 5),
        Text(
          label,
          style: TextStyle(
            color: Colors.white.withValues(alpha: .8),
            fontSize: 12,
            height: 1.4,
          ),
        ),
      ],
    ),
  );
}

class _HomeAction extends StatelessWidget {
  const _HomeAction({
    required this.section,
    required this.description,
    required this.badge,
    required this.colors,
    required this.onOpen,
    this.title,
  });
  final ClinicSection section;
  final String? title;
  final String description;
  final String badge;
  final List<Color> colors;
  final ValueChanged<ClinicSection> onOpen;

  @override
  Widget build(BuildContext context) => ClinicCard(
    key: ValueKey('home-action-${section.name}'),
    onTap: () => onOpen(section),
    gradient: LinearGradient(
      colors: [Colors.white, colors.first.withValues(alpha: .075)],
      begin: Alignment.bottomLeft,
      end: Alignment.topRight,
    ),
    child: LayoutBuilder(
      builder: (context, constraints) {
        final compact =
            constraints.maxWidth < 300 ||
            MediaQuery.textScalerOf(context).scale(14) > 19;
        return Row(
          children: [
            Container(
              width: compact ? 50 : 58,
              height: compact ? 50 : 58,
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  colors: colors,
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                ),
                borderRadius: BorderRadius.circular(19),
                boxShadow: [
                  BoxShadow(
                    color: colors.first.withValues(alpha: .2),
                    blurRadius: 20,
                    offset: const Offset(0, 8),
                  ),
                ],
              ),
              child: Icon(
                section == ClinicSection.quickInvoice
                    ? Icons.receipt_long_outlined
                    : section.icon,
                size: 30,
                color: Colors.white,
              ),
            ),
            const SizedBox(width: 14),
            Expanded(
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title ?? section.title,
                    style: const TextStyle(
                      fontSize: 19,
                      fontWeight: FontWeight.w800,
                      height: 1.2,
                    ),
                  ),
                  const SizedBox(height: 7),
                  Text(
                    description,
                    style: const TextStyle(
                      color: ClinicColors.muted,
                      fontSize: 13,
                      height: 1.5,
                    ),
                  ),
                  const SizedBox(height: 10),
                  ClinicStatusChip(label: badge.toUpperCase()),
                ],
              ),
            ),
            if (!compact) ...[
              const SizedBox(width: 8),
              const Icon(Icons.chevron_right, color: ClinicColors.navy2),
            ],
          ],
        );
      },
    ),
  );
}

class _RecentPatients extends StatelessWidget {
  const _RecentPatients({required this.snapshot, required this.onOpen});
  final ClinicSnapshot snapshot;
  final ValueChanged<ClinicSection> onOpen;

  @override
  Widget build(BuildContext context) => ClinicCard(
    padding: EdgeInsets.zero,
    child: Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        Padding(
          padding: const EdgeInsets.fromLTRB(17, 17, 17, 10),
          child: ClinicSectionHeader(
            eyebrow: snapshot.isPreview
                ? 'Pacientes recientes'
                : 'Directorio de pacientes',
            title: snapshot.patientTotal == null
                ? 'Directorio clínico'
                : '${snapshot.patientTotal} en total',
            trailing: TextButton(
              onPressed: () => onOpen(ClinicSection.patients),
              child: const Text('Ver todos'),
            ),
          ),
        ),
        if (snapshot.patients.isEmpty)
          Padding(
            padding: EdgeInsets.all(18),
            child: Text(
              snapshot.isPreview
                  ? 'No hay pacientes de demostración en esta empresa.'
                  : snapshot.patientTotal == null
                  ? 'El directorio todavía no se ha cargado.'
                  : 'No hay pacientes en esta selección.',
              style: const TextStyle(color: ClinicColors.muted),
            ),
          ),
        for (final patient in snapshot.patients.take(4)) ...[
          const Divider(),
          InkWell(
            onTap: () => onOpen(ClinicSection.patients),
            child: Padding(
              padding: const EdgeInsets.all(17),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    patient.name,
                    style: const TextStyle(
                      fontSize: 14,
                      fontWeight: FontWeight.w800,
                    ),
                  ),
                  const SizedBox(height: 5),
                  if (patient.code != null)
                    Text(
                      patient.code!,
                      style: const TextStyle(
                        fontSize: 12,
                        color: ClinicColors.muted,
                      ),
                    ),
                ],
              ),
            ),
          ),
        ],
      ],
    ),
  );
}
