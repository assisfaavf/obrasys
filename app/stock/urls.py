from django.urls import path

from stock import issue_views, project_stock, receiving_views, views

app_name = "stock"

urlpatterns = [
    path("projects/<int:project_id>/stock/", project_stock.project_stock_view, name="project_stock"),
    path("projects/<int:project_id>/stock/balances/", project_stock.project_stock_balances_view, name="project_stock_balances"),
    path("projects/<int:project_id>/stock/price-history/", project_stock.project_price_history_view, name="project_price_history"),
    path("projects/<int:project_id>/stock/price-history/<int:material_id>/", project_stock.project_material_price_history_view, name="project_material_price_history"),
    path("projects/<int:project_id>/stock/report/", project_stock.project_stock_report_view, name="project_stock_report"),
    path("projects/<int:project_id>/stock/issues/", issue_views.issues_view, name="project_issues"),
    path("projects/<int:project_id>/stock/issues/new/<int:location_id>/", issue_views.issue_create_view, name="project_issue_create"),
    path("projects/<int:project_id>/stock/issues/<int:issue_id>/", issue_views.issue_detail_view, name="project_issue_detail"),
    path("projects/<int:project_id>/stock/measurements/<int:measurement_id>/", issue_views.measurement_issues_view, name="project_measurement_issues"),
    path("projects/<int:project_id>/stock/receipts/", receiving_views.receipts_view, name="project_receipts"),
    path("projects/<int:project_id>/stock/receipts/catalog/<int:destination_id>/", receiving_views.receipt_catalog_view, name="project_receipt_catalog"),
    path("projects/<int:project_id>/stock/receipts/<int:receipt_id>/catalog/<int:destination_id>/", receiving_views.receipt_catalog_view, name="project_receipt_review_catalog"),
    path("projects/<int:project_id>/stock/receipts/<int:receipt_id>/", receiving_views.receipt_review_view, name="project_receipt_review"),
    path("projects/<int:project_id>/stock/receipts/<int:receipt_id>/xml/", receiving_views.receipt_xml_view, name="project_receipt_xml"),
    path("projects/<int:project_id>/stock/receipts/<int:receipt_id>/pdf/", receiving_views.receipt_pdf_view, name="project_receipt_pdf"),
    path("stock/issues/", issue_views.issues_view, name="issues"),
    path("stock/issues/new/<int:location_id>/", issue_views.issue_create_view, name="issue_create"),
    path("stock/issues/<int:issue_id>/", issue_views.issue_detail_view, name="issue_detail"),
    path("measurements/<int:measurement_id>/stock-issues/", issue_views.measurement_issues_view, name="measurement_issues"),
    path("stock/receipts/", receiving_views.receipts_view, name="receipts"),
    path("stock/receipts/catalog/<int:destination_id>/", receiving_views.receipt_catalog_view, name="receipt_catalog"),
    path("stock/receipts/<int:receipt_id>/catalog/<int:destination_id>/", receiving_views.receipt_catalog_view,
         name="receipt_review_catalog"),
    path("stock/receipts/<int:receipt_id>/", receiving_views.receipt_review_view, name="receipt_review"),
    path("stock/receipts/<int:receipt_id>/xml/", receiving_views.receipt_xml_view, name="receipt_xml"),
    path("stock/receipts/<int:receipt_id>/pdf/", receiving_views.receipt_pdf_view, name="receipt_pdf"),
    path("stock/reports/", views.stock_reports_home_view, name="reports_home"),
    path("stock/reports/by-project/", views.stock_by_project_report_view, name="report_by_project"),
    path("stock/reports/by-location/", views.stock_by_location_report_view, name="report_by_location"),
    path("stock/reports/by-material/", views.stock_by_material_report_view, name="report_by_material"),
    path("stock/reports/matrix/", views.stock_matrix_report_view, name="report_matrix"),
    path("stock/reports/movements/", views.stock_movements_report_view, name="report_movements"),
    path("stock/reports/price-history/", views.stock_price_history_report_view, name="report_price_history"),
    path("stock/reports/price-history/<int:material_id>/", views.stock_material_price_history_report_view, name="report_material_price_history"),
]
