import 'package:flutter/material.dart';

import 'theme.dart';

class ClinicCard extends StatelessWidget {
  const ClinicCard({
    super.key,
    required this.child,
    this.onTap,
    this.padding = const EdgeInsets.all(18),
    this.gradient,
    this.color = Colors.white,
    this.border,
    this.radius = 24,
    this.semanticLabel,
  });

  final Widget child;
  final VoidCallback? onTap;
  final EdgeInsetsGeometry padding;
  final Gradient? gradient;
  final Color color;
  final BoxBorder? border;
  final double radius;
  final String? semanticLabel;

  @override
  Widget build(BuildContext context) {
    final shape = BorderRadius.circular(radius);
    final content = Padding(padding: padding, child: child);
    return Semantics(
      container: true,
      button: onTap != null,
      label: semanticLabel,
      child: DecoratedBox(
        decoration: BoxDecoration(
          color: color,
          gradient: gradient,
          border: border ?? Border.all(color: ClinicColors.line),
          borderRadius: shape,
          boxShadow: [
            BoxShadow(
              color: ClinicColors.navy.withValues(alpha: .055),
              blurRadius: 26,
              offset: const Offset(0, 9),
            ),
          ],
        ),
        child: Material(
          type: MaterialType.transparency,
          borderRadius: shape,
          clipBehavior: Clip.antiAlias,
          child: onTap == null
              ? content
              : InkWell(onTap: onTap, borderRadius: shape, child: content),
        ),
      ),
    );
  }
}

class ClinicSectionHeader extends StatelessWidget {
  const ClinicSectionHeader({
    super.key,
    required this.title,
    this.eyebrow,
    this.trailing,
  });

  final String title;
  final String? eyebrow;
  final Widget? trailing;

  @override
  Widget build(BuildContext context) {
    final copy = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        if (eyebrow != null) ...[
          Text(
            eyebrow!.toUpperCase(),
            style: const TextStyle(
              color: ClinicColors.muted,
              fontSize: 11,
              fontWeight: FontWeight.w800,
              letterSpacing: 1.35,
            ),
          ),
          const SizedBox(height: 5),
        ],
        Text(
          title,
          style: const TextStyle(fontSize: 23, fontWeight: FontWeight.w800),
        ),
      ],
    );
    return LayoutBuilder(
      builder: (context, constraints) {
        final stacked =
            constraints.maxWidth < 340 ||
            MediaQuery.textScalerOf(context).scale(14) > 19;
        if (trailing == null) return copy;
        if (stacked) {
          return Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [copy, const SizedBox(height: 8), trailing!],
          );
        }
        return Row(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: [
            Expanded(child: copy),
            const SizedBox(width: 12),
            trailing!,
          ],
        );
      },
    );
  }
}

class ClinicStatusChip extends StatelessWidget {
  const ClinicStatusChip({
    super.key,
    required this.label,
    this.color = ClinicColors.navy2,
    this.background,
    this.icon,
  });

  final String label;
  final Color color;
  final Color? background;
  final IconData? icon;

  @override
  Widget build(BuildContext context) => DecoratedBox(
    decoration: BoxDecoration(
      color: background ?? color.withValues(alpha: .09),
      borderRadius: BorderRadius.circular(20),
    ),
    child: Padding(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 6),
      child: Wrap(
        crossAxisAlignment: WrapCrossAlignment.center,
        spacing: 5,
        runSpacing: 3,
        children: [
          if (icon != null) Icon(icon, size: 15, color: color),
          Text(
            label,
            style: TextStyle(
              color: color,
              fontSize: 10,
              height: 1.25,
              fontWeight: FontWeight.w800,
            ),
          ),
        ],
      ),
    ),
  );
}

Future<void> showClinicPreview(
  BuildContext context, {
  required String title,
  String message = 'Esta función todavía no está conectada al sistema. La vista previa no guarda cambios ni genera documentos.',
  bool isPreview = true,
}) async {
  await showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    builder: (context) => SafeArea(
      top: false,
      child: SingleChildScrollView(
        padding: const EdgeInsets.fromLTRB(22, 4, 22, 24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            ClinicStatusChip(
              label: isPreview
                  ? 'Vista previa · sin guardar'
                  : 'Adaptación nativa pendiente',
              icon: Icons.info_outline,
            ),
            const SizedBox(height: 16),
            Text(title, style: Theme.of(context).textTheme.headlineSmall),
            const SizedBox(height: 12),
            Text(
              isPreview ? message : 'Esta operación no está implementada en el cliente nativo. No se guardan cambios ni se generan documentos.',
              style: const TextStyle(height: 1.5),
            ),
            const SizedBox(height: 22),
            SizedBox(
              width: double.infinity,
              child: FilledButton(
                onPressed: () => Navigator.of(context).pop(),
                child: const Text('Cerrar'),
              ),
            ),
          ],
        ),
      ),
    ),
  );
}

String clinicTime(DateTime value, {bool wallClock = false}) {
  final local = wallClock ? value : value.toLocal();
  final hour = local.hour % 12 == 0 ? 12 : local.hour % 12;
  return '${hour.toString().padLeft(2, '0')}:${local.minute.toString().padLeft(2, '0')} ${local.hour < 12 ? 'AM' : 'PM'}';
}

String clinicShortDate(DateTime value) =>
    '${value.day.toString().padLeft(2, '0')}/${value.month.toString().padLeft(2, '0')}/${value.year}';

class ClinicReadStatus {
  const ClinicReadStatus({
    this.loading = false,
    this.error,
    this.page,
    this.total,
    this.onRetry,
    this.onNext,
    this.onPrevious,
  });
  final bool loading;
  final String? error;
  final int? page;
  final int? total;
  final VoidCallback? onRetry;
  final VoidCallback? onNext;
  final VoidCallback? onPrevious;
  bool get ready => !loading && error == null && page != null;
}

class ClinicReadFeedback extends StatelessWidget {
  const ClinicReadFeedback({super.key, required this.status});
  final ClinicReadStatus status;
  @override
  Widget build(BuildContext context) {
    if (status.loading) {
      return const Padding(
        padding: EdgeInsets.all(20),
        child: Column(
          children: [
            CircularProgressIndicator(),
            SizedBox(height: 12),
            Text('Consultando datos…'),
          ],
        ),
      );
    }
    if (status.error != null) {
      return ClinicCard(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              status.error!,
              style: const TextStyle(color: ClinicColors.danger, height: 1.5),
            ),
            const SizedBox(height: 12),
            if (status.onRetry != null)
              OutlinedButton(
                onPressed: status.onRetry,
                child: const Text('Volver a intentar'),
              ),
          ],
        ),
      );
    }
    return const SizedBox.shrink();
  }
}

class ClinicReadPager extends StatelessWidget {
  const ClinicReadPager({super.key, required this.status});
  final ClinicReadStatus status;
  @override
  Widget build(BuildContext context) {
    if (!status.ready) return const SizedBox.shrink();
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 18),
      child: Column(
        children: [
          Text(
            'Página ${status.page} · ${status.total} en total',
            style: const TextStyle(color: ClinicColors.muted, fontSize: 12),
          ),
          const SizedBox(height: 9),
          Wrap(
            spacing: 10,
            runSpacing: 8,
            children: [
              if (status.onPrevious != null)
                OutlinedButton(
                  onPressed: status.onPrevious,
                  child: const Text('Anterior'),
                ),
              if (status.onNext != null)
                FilledButton(
                  onPressed: status.onNext,
                  child: const Text('Ver siguientes'),
                ),
            ],
          ),
        ],
      ),
    );
  }
}

String clinicLongDate(DateTime value, {bool withWeekday = true}) {
  const months = [
    'enero',
    'febrero',
    'marzo',
    'abril',
    'mayo',
    'junio',
    'julio',
    'agosto',
    'septiembre',
    'octubre',
    'noviembre',
    'diciembre',
  ];
  const days = [
    'lunes',
    'martes',
    'miércoles',
    'jueves',
    'viernes',
    'sábado',
    'domingo',
  ];
  final date = '${value.day} de ${months[value.month - 1]} de ${value.year}';
  return withWeekday ? '${days[value.weekday - 1]}, $date' : date;
}
