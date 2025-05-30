// Cell Vault - Main JavaScript

document.addEventListener('DOMContentLoaded', function() {
    // Initialize animations
    initializeAnimations();
    
    // Initialize charts if they exist on the page
    initializeCharts();
    
    // Initialize freezer map interactions
    initializeFreezerMap();
    
    // Initialize tooltips
    initializeTooltips();
    
    // Add event listeners for form validations
    initializeFormValidations();
});

// Animation functions
function initializeAnimations() {
    // Animate cards entrance
    anime({
        targets: '.card',
        opacity: [0, 1],
        translateY: [20, 0],
        delay: anime.stagger(100),
        easing: 'easeOutExpo'
    });
    
    // Animate sidebar items
    anime({
        targets: '.sidebar ul li',
        translateX: [-30, 0],
        opacity: [0, 1],
        delay: anime.stagger(50),
        easing: 'easeOutExpo'
    });
    
    // Animate stats cards
    anime({
        targets: '.stats-card',
        scale: [0.9, 1],
        opacity: [0, 1],
        delay: anime.stagger(100),
        easing: 'easeOutExpo'
    });
    
    // Pulse animation for alerts
    const lowStockAlerts = document.querySelectorAll('.low-stock-alert');
    if (lowStockAlerts.length > 0) {
        anime({
            targets: '.low-stock-alert',
            scale: [1, 1.05, 1],
            duration: 2000,
            loop: true,
            easing: 'easeInOutQuad'
        });
    }
}

// Chart initialization
function initializeCharts() {
    // Cell line usage chart
    const usageChartEl = document.getElementById('usageChart');
    if (usageChartEl) {
        const usageData = JSON.parse(usageChartEl.getAttribute('data-usage'));
        new Chart(usageChartEl, {
            type: 'bar',
            data: {
                labels: usageData.map(item => item.name),
                datasets: [{
                    label: 'Vials Used',
                    data: usageData.map(item => item.usage),
                    backgroundColor: '#3498db',
                    borderColor: '#2980b9',
                    borderWidth: 1
                }]
            },
            options: {
                responsive: true,
                scales: {
                    y: {
                        beginAtZero: true
                    }
                },
                animation: {
                    duration: 2000,
                    easing: 'easeOutQuart'
                }
            }
        });
    }
    
    // Vial stock chart
    const stockChartEl = document.getElementById('stockChart');
    if (stockChartEl) {
        const stockData = JSON.parse(stockChartEl.getAttribute('data-stock'));
        new Chart(stockChartEl, {
            type: 'doughnut',
            data: {
                labels: stockData.map(item => item.name),
                datasets: [{
                    data: stockData.map(item => item.stock),
                    backgroundColor: [
                        '#3498db', '#2ecc71', '#f39c12', '#e74c3c', '#9b59b6',
                        '#1abc9c', '#d35400', '#34495e', '#16a085', '#27ae60'
                    ]
                }]
            },
            options: {
                responsive: true,
                plugins: {
                    legend: {
                        position: 'right'
                    }
                },
                animation: {
                    animateRotate: true,
                    animateScale: true,
                    duration: 2000,
                    easing: 'easeOutQuart'
                }
            }
        });
    }
    
    // Contamination status chart
    const contaminationChartEl = document.getElementById('contaminationChart');
    if (contaminationChartEl) {
        const contaminationData = JSON.parse(contaminationChartEl.getAttribute('data-contamination'));
        new Chart(contaminationChartEl, {
            type: 'pie',
            data: {
                labels: ['Positive', 'Negative', 'Not Tested'],
                datasets: [{
                    data: [
                        contaminationData.positive,
                        contaminationData.negative,
                        contaminationData.not_tested
                    ],
                    backgroundColor: ['#e74c3c', '#2ecc71', '#f39c12']
                }]
            },
            options: {
                responsive: true,
                plugins: {
                    legend: {
                        position: 'bottom'
                    }
                },
                animation: {
                    animateRotate: true,
                    animateScale: true,
                    duration: 2000,
                    easing: 'easeOutQuart'
                }
            }
        });
    }
}

// Freezer map interactions
function initializeFreezerMap() {
    const freezerCells = document.querySelectorAll('.freezer-cell');
    
    freezerCells.forEach(cell => {
        cell.addEventListener('click', function() {
            const cellLineId = this.getAttribute('data-cell-line-id');
            if (cellLineId) {
                window.location.href = `/cell_line/${cellLineId}`;
            }
        });
        
        // Add hover animation
        cell.addEventListener('mouseenter', function() {
            anime({
                targets: this,
                scale: 1.1,
                duration: 300,
                easing: 'easeOutQuad'
            });
        });
        
        cell.addEventListener('mouseleave', function() {
            anime({
                targets: this,
                scale: 1,
                duration: 300,
                easing: 'easeOutQuad'
            });
        });
    });
}

// Initialize tooltips
function initializeTooltips() {
    const tooltips = document.querySelectorAll('[data-bs-toggle="tooltip"]');
    tooltips.forEach(tooltip => {
        new bootstrap.Tooltip(tooltip);
    });
}

// Form validations
function initializeFormValidations() {
    const forms = document.querySelectorAll('.needs-validation');
    
    forms.forEach(form => {
        form.addEventListener('submit', function(event) {
            if (!form.checkValidity()) {
                event.preventDefault();
                event.stopPropagation();
            }
            
            form.classList.add('was-validated');
        }, false);
    });
}

// Show loading spinner
function showLoading() {
    const loadingContainer = document.createElement('div');
    loadingContainer.className = 'loading-container';
    loadingContainer.innerHTML = '<div class="loading-spinner"></div>';
    document.body.appendChild(loadingContainer);
}

// Hide loading spinner
function hideLoading() {
    const loadingContainer = document.querySelector('.loading-container');
    if (loadingContainer) {
        loadingContainer.remove();
    }
}

// Mobile sidebar toggle
document.addEventListener('DOMContentLoaded', function() {
    const sidebarToggle = document.querySelector('.sidebar-toggle');
    if (sidebarToggle) {
        sidebarToggle.addEventListener('click', function() {
            const sidebar = document.querySelector('.sidebar');
            sidebar.classList.toggle('active');
        });
    }
});

// QR Code generation
function generateQRCode(elementId, data) {
    const element = document.getElementById(elementId);
    if (element) {
        new QRCode(element, {
            text: data,
            width: 128,
            height: 128,
            colorDark: '#2c3e50',
            colorLight: '#ffffff',
            correctLevel: QRCode.CorrectLevel.H
        });
    }
}

// Cell line detail page tabs
document.addEventListener('DOMContentLoaded', function() {
    const tabLinks = document.querySelectorAll('.nav-link[data-bs-toggle="tab"]');
    
    tabLinks.forEach(tab => {
        tab.addEventListener('shown.bs.tab', function(event) {
            const targetId = event.target.getAttribute('href');
            const targetContent = document.querySelector(targetId);
            
            anime({
                targets: targetContent,
                opacity: [0, 1],
                translateY: [10, 0],
                duration: 500,
                easing: 'easeOutQuad'
            });
        });
    });
});

// Batch vial count update
function updateVialCount(batchId, change) {
    const vialCountElement = document.getElementById(`vial-count-${batchId}`);
    if (vialCountElement) {
        let currentCount = parseInt(vialCountElement.textContent);
        currentCount += change;
        
        if (currentCount < 0) currentCount = 0;
        
        vialCountElement.textContent = currentCount;
        
        // Animate the change
        anime({
            targets: vialCountElement,
            scale: [1, 1.2, 1],
            duration: 500,
            easing: 'easeOutElastic(1, .5)'
        });
        
        // Send update to server (would need to implement AJAX call)
    }
}

// Search autocomplete
document.addEventListener('DOMContentLoaded', function() {
    const searchInput = document.querySelector('input[name="query"]');
    if (searchInput) {
        searchInput.addEventListener('input', function() {
            if (this.value.length >= 2) {
                // Would implement AJAX call to get suggestions
                // For now, just animate the input
                anime({
                    targets: this,
                    width: ['100%', '105%', '100%'],
                    duration: 300,
                    easing: 'easeOutQuad'
                });
            }
        });
    }
});

// Notification system
function showNotification(message, type = 'info') {
    const notification = document.createElement('div');
    notification.className = `notification notification-${type}`;
    notification.innerHTML = `
        <div class="notification-content">
            <i class="fas fa-${type === 'success' ? 'check-circle' : type === 'warning' ? 'exclamation-triangle' : type === 'danger' ? 'times-circle' : 'info-circle'}"></i>
            <span>${message}</span>
        </div>
        <button class="notification-close"><i class="fas fa-times"></i></button>
    `;
    
    document.body.appendChild(notification);
    
    // Animate entrance
    anime({
        targets: notification,
        translateX: [50, 0],
        opacity: [0, 1],
        duration: 500,
        easing: 'easeOutQuad'
    });
    
    // Auto-dismiss after 5 seconds
    setTimeout(() => {
        dismissNotification(notification);
    }, 5000);
    
    // Close button
    const closeBtn = notification.querySelector('.notification-close');
    closeBtn.addEventListener('click', function() {
        dismissNotification(notification);
    });
}

function dismissNotification(notification) {
    anime({
        targets: notification,
        translateX: [0, 50],
        opacity: [1, 0],
        duration: 500,
        easing: 'easeOutQuad',
        complete: function() {
            notification.remove();
        }
    });
}

// Landing page animations
document.addEventListener('DOMContentLoaded', function() {
    const landingContainer = document.querySelector('.landing-container');
    if (landingContainer) {
        // Animate the hero section
        anime({
            targets: '.landing-title',
            translateY: [50, 0],
            opacity: [0, 1],
            duration: 1000,
            easing: 'easeOutQuad'
        });
        
        anime({
            targets: '.landing-subtitle',
            translateY: [30, 0],
            opacity: [0, 1],
            duration: 1000,
            delay: 300,
            easing: 'easeOutQuad'
        });
        
        anime({
            targets: '.landing-buttons',
            translateY: [20, 0],
            opacity: [0, 1],
            duration: 1000,
            delay: 600,
            easing: 'easeOutQuad'
        });
        
        // Animate feature cards on scroll
        const featureCards = document.querySelectorAll('.feature-card');
        if (featureCards.length > 0) {
            window.addEventListener('scroll', function() {
                featureCards.forEach(card => {
                    const cardPosition = card.getBoundingClientRect();
                    if (cardPosition.top < window.innerHeight - 100) {
                        card.classList.add('animated');
                    }
                });
            });
        }
    }
});