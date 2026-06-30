#!/usr/bin/env python3
"""
Seed Customer Data Script

Creates sample customer data for testing the segmentation functionality.
This script generates a CSV file with sample customer data that can be uploaded to S3
and used with Athena for segmentation queries.
"""

import csv
import os
import random
from datetime import datetime, timedelta
from typing import List, Dict
import uuid

def generate_sample_customers(count: int = 1000) -> List[Dict]:
    """Generate sample customer data."""
    
    # Sample data pools
    first_names = [
        'John', 'Jane', 'Michael', 'Sarah', 'David', 'Emily', 'Robert', 'Jessica',
        'William', 'Ashley', 'James', 'Amanda', 'Christopher', 'Stephanie', 'Daniel',
        'Melissa', 'Matthew', 'Nicole', 'Anthony', 'Elizabeth', 'Mark', 'Heather',
        'Donald', 'Tiffany', 'Steven', 'Michelle', 'Paul', 'Amber', 'Andrew', 'Kimberly'
    ]
    
    last_names = [
        'Smith', 'Johnson', 'Williams', 'Brown', 'Jones', 'Garcia', 'Miller', 'Davis',
        'Rodriguez', 'Martinez', 'Hernandez', 'Lopez', 'Gonzalez', 'Wilson', 'Anderson',
        'Thomas', 'Taylor', 'Moore', 'Jackson', 'Martin', 'Lee', 'Perez', 'Thompson',
        'White', 'Harris', 'Sanchez', 'Clark', 'Ramirez', 'Lewis', 'Robinson'
    ]
    
    cities = [
        'New York', 'Los Angeles', 'Chicago', 'Houston', 'Phoenix', 'Philadelphia',
        'San Antonio', 'San Diego', 'Dallas', 'San Jose', 'Austin', 'Jacksonville',
        'Fort Worth', 'Columbus', 'Charlotte', 'San Francisco', 'Indianapolis',
        'Seattle', 'Denver', 'Washington', 'Boston', 'El Paso', 'Nashville',
        'Detroit', 'Oklahoma City', 'Portland', 'Las Vegas', 'Memphis', 'Louisville',
        'Baltimore', 'Milwaukee', 'Albuquerque', 'Tucson', 'Fresno', 'Sacramento',
        'Thessaloniki', 'London'
    ]
    
    plans = ['Basic', 'Premium', 'Enterprise', 'Free']
    genders = ['M', 'F', 'Other']
    
    customers = []
    
    for i in range(count):
        # Generate customer data
        customer_id = f"cust_{uuid.uuid4().hex[:12]}"
        first_name = random.choice(first_names)
        last_name = random.choice(last_names)
        
        # Use success@simulator.amazonses.com format with incremental numbers
        email = f"success+{i+1}@simulator.amazonses.com"
        
        # Age distribution: mostly 25-65, some younger/older
        age_weights = [0.1, 0.3, 0.4, 0.15, 0.05]  # 18-24, 25-34, 35-49, 50-64, 65+
        age_ranges = [(18, 24), (25, 34), (35, 49), (50, 64), (65, 80)]
        age_range = random.choices(age_ranges, weights=age_weights)[0]
        age = random.randint(age_range[0], age_range[1])
        
        gender = random.choice(genders)
        city = random.choice(cities)
        
        # Plan distribution: Free (40%), Basic (30%), Premium (25%), Enterprise (5%)
        plan_weights = [0.4, 0.3, 0.25, 0.05]
        plan = random.choices(plans, weights=plan_weights)[0]
        
        # Total spent based on plan and age
        base_spend = {'Free': 0, 'Basic': 50, 'Premium': 200, 'Enterprise': 1000}[plan]
        age_multiplier = 1.0 + (age - 30) * 0.02  # Older customers spend more
        total_spent = round(base_spend * age_multiplier * random.uniform(0.5, 2.0), 2)
        
        # Registration date: mostly within last 2 years
        days_ago = random.randint(1, 730)  # 0-2 years ago
        registration_date = (datetime.now() - timedelta(days=days_ago)).date()
        
        # Last active date: based on plan (premium users more active)
        activity_weights = {'Free': 30, 'Basic': 14, 'Premium': 7, 'Enterprise': 3}
        max_days_inactive = activity_weights[plan]
        days_inactive = random.randint(0, max_days_inactive)
        last_active_date = (datetime.now() - timedelta(days=days_inactive)).date()
        
        customer = {
            'customer_id': customer_id,
            'email': email,
            'first_name': first_name,
            'last_name': last_name,
            'gender': gender,
            'city': city,
            'age': age,
            'plan': plan,
            'last_active_date': last_active_date.isoformat(),
            'total_spent': total_spent,
            'registration_date': registration_date.isoformat()
        }
        
        customers.append(customer)
    
    return customers

def save_customers_to_csv(customers: List[Dict], filename: str = 'customer-data/sample_customers.csv'):
    """Save customers to CSV file."""
    
    # Ensure the customer-data directory exists
    os.makedirs('customer-data', exist_ok=True)
    
    fieldnames = [
        'customer_id', 'email', 'first_name', 'last_name', 'gender', 'city', 'age', 
        'plan', 'last_active_date', 'total_spent', 'registration_date'
    ]
    
    with open(filename, 'w', newline='', encoding='utf-8') as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(customers)
    
    print(f"✅ Generated {len(customers)} sample customers in {filename}")

def print_sample_queries():
    """Print sample SQL queries for testing segmentation."""
    
    queries = [
        {
            'name': 'Premium Customers',
            'description': 'Customers with Premium or Enterprise plans',
            'sql': "SELECT * FROM customers WHERE plan IN ('Premium', 'Enterprise')"
        },
        {
            'name': 'High Value Customers',
            'description': 'Customers who have spent more than $500',
            'sql': "SELECT * FROM customers WHERE total_spent > 500"
        },
        {
            'name': 'Young Adults in Major Cities',
            'description': 'Customers aged 25-35 in New York, Los Angeles, Chicago, London, or Thessaloniki',
            'sql': "SELECT * FROM customers WHERE age BETWEEN 25 AND 35 AND city IN ('New York', 'Los Angeles', 'Chicago', 'London', 'Thessaloniki')"
        },
        {
            'name': 'Recently Active Premium Users',
            'description': 'Premium customers active in the last 7 days',
            'sql': "SELECT * FROM customers WHERE plan = 'Premium' AND last_active_date >= date_add('day', -7, current_date)"
        },
        {
            'name': 'Female Customers Over 40',
            'description': 'Female customers aged 40 and above',
            'sql': "SELECT * FROM customers WHERE gender = 'F' AND age >= 40"
        },
        {
            'name': 'International Customers',
            'description': 'Customers in London or Thessaloniki',
            'sql': "SELECT * FROM customers WHERE city IN ('London', 'Thessaloniki')"
        }
    ]
    
    print("\n" + "="*60)
    print("SAMPLE SEGMENTATION QUERIES")
    print("="*60)
    
    for i, query in enumerate(queries, 1):
        print(f"\n{i}. {query['name']}")
        print(f"   Description: {query['description']}")
        print(f"   SQL: {query['sql']}")
    
    print("\n" + "="*60)
    print("USAGE INSTRUCTIONS:")
    print("1. Upload the generated CSV file to your S3 customer data bucket")
    print("2. Use the Streamlit UI to create segments with the above queries")
    print("3. Run segment queries to see the batch processing workflow")
    print("="*60)

if __name__ == "__main__":
    print("🚀 Generating sample customer data for segmentation testing...")
    
    # Generate sample customers
    customers = generate_sample_customers(1000)
    
    # Save to CSV
    save_customers_to_csv(customers)
    
    # Print sample statistics
    plans = {}
    cities = {}
    age_groups = {'18-24': 0, '25-34': 0, '35-49': 0, '50-64': 0, '65+': 0}
    
    for customer in customers:
        # Plan distribution
        plan = customer['plan']
        plans[plan] = plans.get(plan, 0) + 1
        
        # City distribution (top 5)
        city = customer['city']
        cities[city] = cities.get(city, 0) + 1
        
        # Age group distribution
        age = customer['age']
        if age < 25:
            age_groups['18-24'] += 1
        elif age < 35:
            age_groups['25-34'] += 1
        elif age < 50:
            age_groups['35-49'] += 1
        elif age < 65:
            age_groups['50-64'] += 1
        else:
            age_groups['65+'] += 1
    
    print(f"\n📊 SAMPLE DATA STATISTICS:")
    print(f"Total Customers: {len(customers)}")
    print(f"\nPlan Distribution:")
    for plan, count in sorted(plans.items()):
        percentage = (count / len(customers)) * 100
        print(f"  {plan}: {count} ({percentage:.1f}%)")
    
    print(f"\nTop 5 Cities:")
    top_cities = sorted(cities.items(), key=lambda x: x[1], reverse=True)[:5]
    for city, count in top_cities:
        percentage = (count / len(customers)) * 100
        print(f"  {city}: {count} ({percentage:.1f}%)")
    
    print(f"\nAge Distribution:")
    for age_group, count in age_groups.items():
        percentage = (count / len(customers)) * 100
        print(f"  {age_group}: {count} ({percentage:.1f}%)")
    
    # Print sample queries
    print_sample_queries()