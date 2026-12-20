import 'package:flutter/material.dart';

import 'clinical_form_models.dart';
import 'clinical_photo_models.dart';

const clinicCompanies = <ClinicCompany>[
  ClinicCompany('hospital_mia', 'Hospital Mía', 'H'),
  ClinicCompany('medical_spa', 'Medical Spa', 'M'),
  ClinicCompany('luque_aestetic', 'Luque Aestetic', 'L'),
  ClinicCompany('serviciosmedicos', 'Servicios Médicos', 'S'),
];

String clinicDate(DateTime value) =>
    '${value.year.toString().padLeft(4, '0')}-${value.month.toString().padLeft(2, '0')}-${value.day.toString().padLeft(2, '0')}';

const clinicAgendaViews = {
  'day',
  'week',
  'month',
  'agenda',
  'upcoming',
  'year',
};

class ClinicalCalendarSelection {
  const ClinicalCalendarSelection(this.date, this.view);
  final DateTime date;
  final String view;
}

class ClinicalCalendarDay {
  const ClinicalCalendarDay(this.date, this.total);
  final DateTime date;
  final int total;
}

class ClinicalCalendarMonth {
  const ClinicalCalendarMonth(this.month, this.total);
  final DateTime month;
  final int total;
}

class ClinicalAgendaCalendar {
  const ClinicalAgendaCalendar({
    required this.view,
    required this.rangeStart,
    required this.rangeEnd,
    required this.previousDate,
    required this.nextDate,
    required this.searchScope,
    required this.days,
    required this.months,
  });
  final String view;
  final DateTime rangeStart, rangeEnd;
  final DateTime? previousDate, nextDate;
  final String searchScope;
  final List<ClinicalCalendarDay> days;
  final List<ClinicalCalendarMonth> months;
}

enum ClinicSection {
  home('Inicio', Icons.home_outlined),
  patients('Pacientes', Icons.person_outline),
  quickInvoice('Facturación rápida', Icons.add),
  invoices('Ver Facturas', Icons.receipt_long_outlined),
  inventory('Productos', Icons.inventory_2_outlined),
  agenda('Citas', Icons.calendar_month_outlined),
  functions('Más funciones', Icons.grid_view_rounded);

  const ClinicSection(this.title, this.icon);
  final String title;
  final IconData icon;
}

class ClinicCompany {
  const ClinicCompany(this.slug, this.name, this.initial);
  final String slug;
  final String name;
  final String initial;
}

class PatientSummary {
  const PatientSummary({
    required this.id,
    required this.name,
    this.code,
    this.canViewDetail = true,
    this.canEdit = false,
    this.canViewRecord = false,
    this.canViewRecipes = false,
    this.canViewDocuments = false,
    this.canViewTreatments = false,
    this.canViewPlans = false,
    this.canViewControls = false,
  });
  final String id;
  final String name;
  final String? code;
  final bool canViewDetail;
  final bool canEdit;
  final bool canViewRecord;
  final bool canViewRecipes;
  final bool canViewDocuments;
  final bool canViewTreatments, canViewPlans, canViewControls;
}

class AppointmentSummary {
  const AppointmentSummary({
    required this.id,
    required this.patientName,
    required this.startsAt,
    required this.endsAt,
    this.service,
    this.professional,
    this.serviceColor = 0xFF7C55D9,
    this.professionalColor = 0xFF2269B3,
    this.virtual = false,
    this.paid = false,
    this.courtesy = false,
    this.status = 'Confirmada',
    this.wallClock = false,
    this.canEdit = false,
    this.linkedControls = const [],
    this.controlActions = const [],
    this.actions = const [],
    this.photos,
  });
  final String id;
  final String patientName;
  final DateTime startsAt;
  final DateTime endsAt;
  final String? service;
  final String? professional;
  final int? serviceColor;
  final int? professionalColor;
  final bool virtual;
  final bool? paid;
  final bool? courtesy;
  final String status;
  final bool canEdit;

  /// API values are clinic wall-clock components, never device-zone instants.
  final bool wallClock;
  final List<ClinicalLinkedControlDescriptor> linkedControls;
  final List<ClinicalAppointmentControlAction> controlActions;
  final List<ClinicalAppointmentAction> actions;
  final ClinicalPhotoDescriptor? photos;
  DateTime get displayStart => wallClock ? startsAt : startsAt.toLocal();
  DateTime get displayEnd => wallClock ? endsAt : endsAt.toLocal();
}

class ClinicSnapshot {
  const ClinicSnapshot({
    required this.company,
    required this.date,
    this.userName = 'Vista previa',
    this.patients = const [],
    this.appointments = const [],
    this.patientTotal = 0,
    this.productTotal = 0,
    this.invoiceTotal = 0,
    this.isPreview = true,
    this.appointmentTotal,
    this.pendingAppointmentTotal,
  });
  final ClinicCompany company;
  final DateTime date;
  final String userName;
  final List<PatientSummary> patients;
  final List<AppointmentSummary> appointments;
  final int? patientTotal;
  final int? productTotal;
  final int? invoiceTotal;
  final bool isPreview;
  final int? appointmentTotal;
  final int? pendingAppointmentTotal;
}
